//! Stack lowering and the RV32IM emitter. Floating-point operations stay in the
//! IR; only the emitter selects the corresponding libgcc helper.

use crate::model::*;
use std::collections::BTreeSet;
use std::fmt::Write;

pub type TempId = usize;
pub type FuncId = usize;
pub type LabelId = usize;

#[derive(Clone, Debug, Eq, PartialEq)]
pub enum IrOp {
    Const {
        dst: TempId,
        ty: ValType,
        bits: u32,
    },
    LocalGet {
        dst: TempId,
        local: usize,
    },
    LocalSet {
        local: usize,
        src: TempId,
    },
    Move {
        dst: TempId,
        src: TempId,
    },
    I32Bin {
        dst: TempId,
        op: IntOp,
        a: TempId,
        b: TempId,
    },
    I32Eqz {
        dst: TempId,
        src: TempId,
    },
    F32Bin {
        dst: TempId,
        op: FpBinOp,
        a: TempId,
        b: TempId,
    },
    F32Unary {
        dst: TempId,
        op: FpUnaryOp,
        src: TempId,
    },
    F32Compare {
        dst: TempId,
        op: CompareOp,
        a: TempId,
        b: TempId,
    },
    Call {
        dst: Option<TempId>,
        function: FuncId,
        args: Vec<TempId>,
    },
    Label(LabelId),
    Jump(LabelId),
    Branch {
        cond: TempId,
        target: LabelId,
        if_zero: bool,
    },
    Return(Option<TempId>),
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct IrInstr {
    pub op: IrOp,
    pub pos: Pos,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct IrFunction {
    pub id: FuncId,
    pub export: Option<String>,
    pub params: Vec<ValType>,
    pub locals: Vec<ValType>,
    pub result: Option<ValType>,
    pub ntemps: usize,
    pub code: Vec<IrInstr>,
    pub pos: Pos,
}

#[derive(Clone, Debug, Default, Eq, PartialEq)]
pub struct IrModule {
    pub funcs: Vec<IrFunction>,
}

struct Control {
    target: LabelId,
    result: Option<TempId>,
    // A block may have no fallthrough but still have an incoming branch.
    branched_to: bool,
}

struct Lowerer<'a> {
    module: &'a Module,
    func: &'a Function,
    stack: Vec<TempId>,
    controls: Vec<Control>,
    ntemps: usize,
    nlabels: usize,
    code: Vec<IrInstr>,
}

impl<'a> Lowerer<'a> {
    fn new(module: &'a Module, func: &'a Function) -> Self {
        Self {
            module,
            func,
            stack: Vec::new(),
            controls: Vec::new(),
            ntemps: 0,
            nlabels: 0,
            code: Vec::new(),
        }
    }

    fn temp(&mut self) -> TempId {
        let id = self.ntemps;
        self.ntemps += 1;
        id
    }

    fn push(&mut self) -> TempId {
        let id = self.temp();
        self.stack.push(id);
        id
    }

    fn pop(&mut self, pos: Pos) -> Result<TempId, Diagnostic> {
        self.stack
            .pop()
            .ok_or_else(|| Diagnostic::new("lower", pos, "operand stack is empty"))
    }

    fn peek(&self, pos: Pos) -> Result<TempId, Diagnostic> {
        self.stack
            .last()
            .copied()
            .ok_or_else(|| Diagnostic::new("lower", pos, "operand stack is empty"))
    }

    fn label(&mut self) -> LabelId {
        let id = self.nlabels;
        self.nlabels += 1;
        id
    }

    fn add(&mut self, op: IrOp, pos: Pos) {
        self.code.push(IrInstr { op, pos });
    }

    fn local(&self, index: &Index, pos: Pos) -> Result<usize, Diagnostic> {
        let id = resolved(index, pos)?;
        if id >= self.func.params.len() + self.func.locals.len() {
            return Err(Diagnostic::new(
                "lower",
                pos,
                format!("local index {id} out of range"),
            ));
        }
        Ok(id)
    }

    // False means no emitted execution path reaches the end of this sequence.
    fn body(&mut self, nodes: &[Node]) -> Result<bool, Diagnostic> {
        for node in nodes {
            let reachable = match node {
                Node::Instr(instr) => self.instr(instr)?,
                Node::Block(block) => self.block(block)?,
            };
            if !reachable {
                return Ok(false);
            }
        }
        Ok(true)
    }

    fn instr(&mut self, instr: &Instr) -> Result<bool, Diagnostic> {
        let pos = instr.pos;
        match &instr.op {
            Op::I32Const(bits) | Op::F32Const(bits) => {
                let ty = if matches!(instr.op, Op::I32Const(_)) {
                    ValType::I32
                } else {
                    ValType::F32
                };
                let dst = self.push();
                self.add(
                    IrOp::Const {
                        dst,
                        ty,
                        bits: *bits,
                    },
                    pos,
                );
            }
            Op::LocalGet(index) => {
                let local = self.local(index, pos)?;
                let dst = self.push();
                self.add(IrOp::LocalGet { dst, local }, pos);
            }
            Op::LocalSet(index) | Op::LocalTee(index) => {
                let local = self.local(index, pos)?;
                let src = if matches!(instr.op, Op::LocalTee(_)) {
                    self.peek(pos)?
                } else {
                    self.pop(pos)?
                };
                self.add(IrOp::LocalSet { local, src }, pos);
            }
            Op::I32Bin(op) => {
                let b = self.pop(pos)?;
                let a = self.pop(pos)?;
                let dst = self.push();
                self.add(IrOp::I32Bin { dst, op: *op, a, b }, pos);
            }
            Op::F32Bin(op) => {
                let b = self.pop(pos)?;
                let a = self.pop(pos)?;
                let dst = self.push();
                self.add(IrOp::F32Bin { dst, op: *op, a, b }, pos);
            }
            Op::F32Compare(op) => {
                let b = self.pop(pos)?;
                let a = self.pop(pos)?;
                let dst = self.push();
                self.add(IrOp::F32Compare { dst, op: *op, a, b }, pos);
            }
            Op::F32Unary(op) => {
                let src = self.pop(pos)?;
                let dst = self.push();
                self.add(IrOp::F32Unary { dst, op: *op, src }, pos);
            }
            Op::I32Eqz => {
                let src = self.pop(pos)?;
                let dst = self.push();
                self.add(IrOp::I32Eqz { dst, src }, pos);
            }
            Op::Call(index) => {
                let function = resolved(index, pos)?;
                let callee = self.module.funcs.get(function).ok_or_else(|| {
                    Diagnostic::new(
                        "lower",
                        pos,
                        format!("function index {function} out of range"),
                    )
                })?;
                let mut args = Vec::with_capacity(callee.params.len());
                for _ in &callee.params {
                    args.push(self.pop(pos)?);
                }
                args.reverse();
                let dst = callee.result.map(|_| self.push());
                self.add(
                    IrOp::Call {
                        dst,
                        function,
                        args,
                    },
                    pos,
                );
            }
            Op::Br(index) => return self.branch(index, false, pos),
            Op::BrIf(index) => return self.branch(index, true, pos),
            Op::Return => {
                let value = self.func.result.map(|_| self.pop(pos)).transpose()?;
                self.add(IrOp::Return(value), pos);
                return Ok(false);
            }
            Op::Drop => {
                self.pop(pos)?;
            }
            Op::Nop => {}
        }
        Ok(true)
    }

    fn branch(&mut self, index: &Index, conditional: bool, pos: Pos) -> Result<bool, Diagnostic> {
        let depth = resolved(index, pos)?;
        if depth > self.controls.len() {
            return Err(Diagnostic::new(
                "lower",
                pos,
                format!("branch depth {depth} out of range"),
            ));
        }
        let cond = if conditional {
            Some(self.pop(pos)?)
        } else {
            None
        };
        if depth == self.controls.len() {
            let value = self.func.result.map(|_| self.peek(pos)).transpose()?;
            if let Some(cond) = cond {
                let skip = self.label();
                self.add(
                    IrOp::Branch {
                        cond,
                        target: skip,
                        if_zero: true,
                    },
                    pos,
                );
                self.add(IrOp::Return(value), pos);
                self.add(IrOp::Label(skip), pos);
                return Ok(true);
            }
            self.add(IrOp::Return(value), pos);
            return Ok(false);
        }

        let frame = self.controls.len() - 1 - depth;
        let target = self.controls[frame].target;
        let result = self.controls[frame].result;
        self.controls[frame].branched_to = true;
        // br_if consumes its condition, but retains the result operand on its
        // untaken path. Perform the result copy only on the taken path.
        let value = result.map(|_| self.peek(pos)).transpose()?;
        match (cond, result) {
            (Some(cond), Some(dst)) => {
                let skip = self.label();
                self.add(
                    IrOp::Branch {
                        cond,
                        target: skip,
                        if_zero: true,
                    },
                    pos,
                );
                self.add(
                    IrOp::Move {
                        dst,
                        src: value.unwrap(),
                    },
                    pos,
                );
                self.add(IrOp::Jump(target), pos);
                self.add(IrOp::Label(skip), pos);
            }
            (Some(cond), None) => self.add(
                IrOp::Branch {
                    cond,
                    target,
                    if_zero: false,
                },
                pos,
            ),
            (None, result) => {
                if let Some(dst) = result {
                    self.add(
                        IrOp::Move {
                            dst,
                            src: value.unwrap(),
                        },
                        pos,
                    );
                }
                self.add(IrOp::Jump(target), pos);
            }
        }
        Ok(conditional)
    }

    fn finish_arm(
        &mut self,
        reachable: bool,
        base: &[TempId],
        result: Option<TempId>,
        pos: Pos,
    ) -> Result<(), Diagnostic> {
        if reachable {
            if self.stack.len() != base.len() + usize::from(result.is_some()) {
                return Err(Diagnostic::new(
                    "lower",
                    pos,
                    "unexpected operand stack at block end",
                ));
            }
            if let Some(dst) = result {
                let src = self.pop(pos)?;
                self.add(IrOp::Move { dst, src }, pos);
            }
        }
        self.stack = base.to_vec();
        Ok(())
    }

    fn block(&mut self, block: &Block) -> Result<bool, Diagnostic> {
        let pos = block.pos;
        let end = self.label();
        let result = block.result.map(|_| self.temp());
        let else_label = if block.kind == BlockKind::If {
            let cond = self.pop(pos)?;
            let label = self.label();
            self.add(
                IrOp::Branch {
                    cond,
                    target: label,
                    if_zero: true,
                },
                pos,
            );
            Some(label)
        } else {
            None
        };
        let base = self.stack.clone();
        let is_loop = block.kind == BlockKind::Loop;
        let target = if is_loop {
            let start = self.label();
            self.add(IrOp::Label(start), pos);
            start
        } else {
            end
        };
        self.controls.push(Control {
            target,
            result: if is_loop { None } else { result },
            branched_to: false,
        });
        let then_reachable = self.body(&block.body)?;
        self.finish_arm(then_reachable, &base, result, pos)?;
        let mut fallthrough = then_reachable;
        if let Some(else_label) = else_label {
            if then_reachable {
                self.add(IrOp::Jump(end), pos);
            }
            self.add(IrOp::Label(else_label), pos);
            let else_reachable = if let Some(body) = &block.else_body {
                self.body(body)?
            } else {
                if result.is_some() {
                    return Err(Diagnostic::new(
                        "lower",
                        pos,
                        "an if with a result requires an else arm",
                    ));
                }
                true
            };
            self.finish_arm(else_reachable, &base, result, pos)?;
            fallthrough |= else_reachable;
        }
        let control = self.controls.pop().unwrap();
        let reachable = fallthrough || (!is_loop && control.branched_to);
        self.add(IrOp::Label(end), pos);
        if reachable && let Some(result) = result {
            self.stack.push(result);
        }
        Ok(reachable)
    }
}

fn resolved(index: &Index, pos: Pos) -> Result<usize, Diagnostic> {
    match index {
        Index::Number(index) => Ok(*index as usize),
        Index::Name(name) => Err(Diagnostic::new(
            "lower",
            pos,
            format!("unresolved index {name}; run validation first"),
        )),
    }
}

pub fn lower(module: &Module) -> Result<IrModule, Diagnostic> {
    let mut funcs = Vec::with_capacity(module.funcs.len());
    for (id, func) in module.funcs.iter().enumerate() {
        let mut lowerer = Lowerer::new(module, func);
        if lowerer.body(&func.body)? {
            let value = func.result.map(|_| lowerer.pop(func.pos)).transpose()?;
            if !lowerer.stack.is_empty() {
                return Err(Diagnostic::new(
                    "lower",
                    func.pos,
                    "unexpected operand stack at function end",
                ));
            }
            lowerer.add(IrOp::Return(value), func.pos);
        }
        funcs.push(IrFunction {
            id,
            export: func.export.clone(),
            params: func.params.iter().map(|p| p.ty).collect(),
            locals: func.locals.iter().map(|l| l.ty).collect(),
            result: func.result,
            ntemps: lowerer.ntemps,
            code: lowerer.code,
            pos: func.pos,
        });
    }
    Ok(IrModule { funcs })
}

fn int_name(op: IntOp) -> &'static str {
    match op {
        IntOp::Add => "add",
        IntOp::Sub => "sub",
        IntOp::Mul => "mul",
        IntOp::Eq => "eq",
        IntOp::Ne => "ne",
        IntOp::LtS => "lt_s",
        IntOp::GtS => "gt_s",
        IntOp::LeS => "le_s",
        IntOp::GeS => "ge_s",
    }
}

fn fp_name(op: FpBinOp) -> &'static str {
    match op {
        FpBinOp::Add => "add",
        FpBinOp::Sub => "sub",
        FpBinOp::Mul => "mul",
        FpBinOp::Div => "div",
    }
}

fn cmp_name(op: CompareOp) -> &'static str {
    match op {
        CompareOp::Eq => "eq",
        CompareOp::Ne => "ne",
        CompareOp::Lt => "lt",
        CompareOp::Gt => "gt",
        CompareOp::Le => "le",
        CompareOp::Ge => "ge",
    }
}

fn format_op(op: &IrOp) -> String {
    match op {
        IrOp::Const { dst, ty, bits } => format!("t{dst} = {ty}.const 0x{bits:08x}"),
        IrOp::LocalGet { dst, local } => format!("t{dst} = local[{local}]"),
        IrOp::LocalSet { local, src } => format!("local[{local}] = t{src}"),
        IrOp::Move { dst, src } => format!("t{dst} = t{src}"),
        IrOp::I32Bin { dst, op, a, b } => format!("t{dst} = i32.{} t{a}, t{b}", int_name(*op)),
        IrOp::I32Eqz { dst, src } => format!("t{dst} = i32.eqz t{src}"),
        IrOp::F32Bin { dst, op, a, b } => format!("t{dst} = f32.{} t{a}, t{b}", fp_name(*op)),
        IrOp::F32Unary { dst, op, src } => format!(
            "t{dst} = f32.{} t{src}",
            match op {
                FpUnaryOp::Neg => "neg",
                FpUnaryOp::Abs => "abs",
            }
        ),
        IrOp::F32Compare { dst, op, a, b } => format!("t{dst} = f32.{} t{a}, t{b}", cmp_name(*op)),
        IrOp::Call {
            dst,
            function,
            args,
        } => {
            let result = dst.map(|t| format!("t{t} = ")).unwrap_or_default();
            let args = args
                .iter()
                .map(|a| format!("t{a}"))
                .collect::<Vec<_>>()
                .join(", ");
            format!("{result}call func{function}({args})")
        }
        IrOp::Label(label) => format!("L{label}:"),
        IrOp::Jump(label) => format!("jump L{label}"),
        IrOp::Branch {
            cond,
            target,
            if_zero,
        } => format!(
            "{} t{cond}, L{target}",
            if *if_zero { "br_unless" } else { "br_if" }
        ),
        IrOp::Return(src) => src
            .map(|t| format!("return t{t}"))
            .unwrap_or_else(|| "return".into()),
    }
}

pub fn dump_ir(module: &IrModule) -> String {
    let mut out = String::new();
    for f in &module.funcs {
        let params = f
            .params
            .iter()
            .map(ToString::to_string)
            .collect::<Vec<_>>()
            .join(", ");
        let result = f.result.map(|ty| format!(" -> {ty}")).unwrap_or_default();
        writeln!(out, "func{}({params}){result}", f.id).unwrap();
        if let Some(name) = &f.export {
            writeln!(out, "  ; export {name:?}").unwrap();
        }
        if !f.locals.is_empty() {
            writeln!(
                out,
                "  ; {} declared locals; {} temporaries",
                f.locals.len(),
                f.ntemps
            )
            .unwrap();
        }
        for instr in &f.code {
            let indent = if matches!(instr.op, IrOp::Label(_)) {
                "  "
            } else {
                "    "
            };
            writeln!(out, "{indent}{}", format_op(&instr.op)).unwrap();
        }
        out.push('\n');
    }
    out
}

struct Frame {
    nlocals: usize,
    ra_offset: u32,
    size: u32,
}

impl Frame {
    fn new(func: &IrFunction) -> Result<Self, Diagnostic> {
        let nlocals = func.params.len().checked_add(func.locals.len());
        let bytes = nlocals
            .and_then(|n| n.checked_add(func.ntemps))
            .and_then(|n| n.checked_mul(4));
        let size = bytes.and_then(|n| n.checked_add(19)).map(|n| n & !15);
        match (nlocals, bytes, size) {
            (Some(nlocals), Some(bytes), Some(size)) if size <= i32::MAX as usize => Ok(Self {
                nlocals,
                ra_offset: bytes as u32,
                size: size as u32,
            }),
            _ => Err(Diagnostic::new(
                "emit",
                func.pos,
                "stack frame exceeds the RV32 address range",
            )),
        }
    }

    fn temp(&self, id: TempId) -> u32 {
        (4 * (self.nlocals + id)) as u32
    }
}

fn check_ir(module: &IrModule) -> Result<(), Diagnostic> {
    for (id, func) in module.funcs.iter().enumerate() {
        let fail = |pos, message| Diagnostic::new("emit", pos, message);
        if func.id != id {
            return Err(fail(
                func.pos,
                "IR function IDs must match their module indices",
            ));
        }
        if func.params.len() > 8 {
            return Err(fail(
                func.pos,
                "more than 8 parameters are not supported by the RV32IM backend",
            ));
        }
        if func.export.as_ref().is_some_and(|s| s.contains('\0')) {
            return Err(fail(
                func.pos,
                "an export containing NUL cannot be addressed by the C runtime",
            ));
        }
        Frame::new(func)?;
        let nlocals = func.params.len() + func.locals.len();
        let mut labels = BTreeSet::new();
        for instr in &func.code {
            if let IrOp::Label(label) = instr.op
                && !labels.insert(label)
            {
                return Err(fail(instr.pos, "duplicate IR label"));
            }
        }
        for instr in &func.code {
            let mut temps = Vec::new();
            let mut local = None;
            let mut target = None;
            match &instr.op {
                IrOp::Const { dst, .. } => temps.push(*dst),
                IrOp::LocalGet { dst, local: index } => {
                    temps.push(*dst);
                    local = Some(*index);
                }
                IrOp::LocalSet { src, local: index } => {
                    temps.push(*src);
                    local = Some(*index);
                }
                IrOp::Move { dst, src }
                | IrOp::I32Eqz { dst, src }
                | IrOp::F32Unary { dst, src, .. } => temps.extend([*dst, *src]),
                IrOp::I32Bin { dst, a, b, .. }
                | IrOp::F32Bin { dst, a, b, .. }
                | IrOp::F32Compare { dst, a, b, .. } => temps.extend([*dst, *a, *b]),
                IrOp::Call {
                    dst,
                    function,
                    args,
                } => {
                    let callee = module
                        .funcs
                        .get(*function)
                        .ok_or_else(|| fail(instr.pos, "invalid IR callee"))?;
                    if args.len() != callee.params.len() || dst.is_some() != callee.result.is_some()
                    {
                        return Err(fail(
                            instr.pos,
                            "IR call does not match the function signature",
                        ));
                    }
                    temps.extend(args);
                    temps.extend(dst);
                }
                IrOp::Label(_) => {}
                IrOp::Jump(label) => target = Some(label),
                IrOp::Branch {
                    cond,
                    target: label,
                    ..
                } => {
                    temps.push(*cond);
                    target = Some(label);
                }
                IrOp::Return(src) => {
                    if src.is_some() != func.result.is_some() {
                        return Err(fail(
                            instr.pos,
                            "IR return does not match the function result",
                        ));
                    }
                    temps.extend(src);
                }
            }
            if temps.iter().any(|t| *t >= func.ntemps) {
                return Err(fail(instr.pos, "invalid IR temporary"));
            }
            if local.is_some_and(|l| l >= nlocals) {
                return Err(fail(instr.pos, "invalid IR local"));
            }
            if target.is_some_and(|label| !labels.contains(label)) {
                return Err(fail(instr.pos, "undefined IR label"));
            }
        }
    }
    Ok(())
}

struct Emitter<'a> {
    func: &'a IrFunction,
    frame: Frame,
    out: String,
}

fn symbol(id: FuncId) -> String {
    format!(".Lwat_fn{id}")
}

impl<'a> Emitter<'a> {
    fn line(&mut self, text: &str) {
        writeln!(self.out, "    {text}").unwrap();
    }
    fn label(&self, id: LabelId) -> String {
        format!(".Lwat_fn{}_L{id}", self.func.id)
    }

    fn load(&mut self, reg: &str, offset: u32) {
        if offset <= 2047 {
            self.line(&format!("lw {reg}, {offset}(sp)"));
        } else {
            self.line(&format!("li t2, {offset}"));
            self.line("add t2, sp, t2");
            self.line(&format!("lw {reg}, 0(t2)"));
        }
    }

    fn store(&mut self, reg: &str, offset: u32) {
        if offset <= 2047 {
            self.line(&format!("sw {reg}, {offset}(sp)"));
        } else {
            self.line(&format!("li t2, {offset}"));
            self.line("add t2, sp, t2");
            self.line(&format!("sw {reg}, 0(t2)"));
        }
    }

    fn load_temp(&mut self, reg: &str, temp: TempId) {
        self.load(reg, self.frame.temp(temp));
    }
    fn store_temp(&mut self, reg: &str, temp: TempId) {
        self.store(reg, self.frame.temp(temp));
    }

    fn prologue(&mut self) {
        if self.frame.size <= 2048 {
            self.line(&format!("addi sp, sp, -{}", self.frame.size));
        } else {
            self.line(&format!("li t0, {}", self.frame.size));
            self.line("sub sp, sp, t0");
        }
        self.store("ra", self.frame.ra_offset);
        for i in 0..self.func.params.len() {
            self.store(&format!("a{i}"), (4 * i) as u32);
        }
        for i in self.func.params.len()..self.frame.nlocals {
            self.store("zero", (4 * i) as u32);
        }
    }

    fn epilogue(&mut self) {
        self.load("ra", self.frame.ra_offset);
        if self.frame.size <= 2047 {
            self.line(&format!("addi sp, sp, {}", self.frame.size));
        } else {
            self.line(&format!("li t0, {}", self.frame.size));
            self.line("add sp, sp, t0");
        }
        self.line("ret");
    }

    fn binary_args(&mut self, a: TempId, b: TempId, left: &str, right: &str) {
        self.load_temp(left, a);
        self.load_temp(right, b);
    }

    fn instr(&mut self, instr: &IrInstr, last: bool) {
        match &instr.op {
            IrOp::Const { dst, bits, .. } => {
                self.line(&format!("li t0, 0x{bits:08x}"));
                self.store_temp("t0", *dst);
            }
            IrOp::LocalGet { dst, local } => {
                self.load("t0", (4 * local) as u32);
                self.store_temp("t0", *dst);
            }
            IrOp::LocalSet { local, src } => {
                self.load_temp("t0", *src);
                self.store("t0", (4 * local) as u32);
            }
            IrOp::Move { dst, src } => {
                self.load_temp("t0", *src);
                self.store_temp("t0", *dst);
            }
            IrOp::I32Bin { dst, op, a, b } => {
                self.binary_args(*a, *b, "t0", "t1");
                match op {
                    IntOp::Add => self.line("add t0, t0, t1"),
                    IntOp::Sub => self.line("sub t0, t0, t1"),
                    IntOp::Mul => self.line("mul t0, t0, t1"),
                    IntOp::LtS => self.line("slt t0, t0, t1"),
                    IntOp::GtS => self.line("slt t0, t1, t0"),
                    IntOp::LeS => {
                        self.line("slt t0, t1, t0");
                        self.line("xori t0, t0, 1");
                    }
                    IntOp::GeS => {
                        self.line("slt t0, t0, t1");
                        self.line("xori t0, t0, 1");
                    }
                    IntOp::Eq => {
                        self.line("xor t0, t0, t1");
                        self.line("seqz t0, t0");
                    }
                    IntOp::Ne => {
                        self.line("xor t0, t0, t1");
                        self.line("snez t0, t0");
                    }
                }
                self.store_temp("t0", *dst);
            }
            IrOp::I32Eqz { dst, src } => {
                self.load_temp("t0", *src);
                self.line("seqz t0, t0");
                self.store_temp("t0", *dst);
            }
            IrOp::F32Bin { dst, op, a, b } => {
                self.binary_args(*a, *b, "a0", "a1");
                let helper = match op {
                    FpBinOp::Add => "__addsf3",
                    FpBinOp::Sub => "__subsf3",
                    FpBinOp::Mul => "__mulsf3",
                    FpBinOp::Div => "__divsf3",
                };
                self.line(&format!("call {helper}"));
                self.store_temp("a0", *dst);
            }
            IrOp::F32Unary { dst, op, src } => {
                self.load_temp("t0", *src);
                match op {
                    FpUnaryOp::Neg => {
                        self.line("li t1, 0x80000000");
                        self.line("xor t0, t0, t1");
                    }
                    FpUnaryOp::Abs => {
                        self.line("li t1, 0x7fffffff");
                        self.line("and t0, t0, t1");
                    }
                }
                self.store_temp("t0", *dst);
            }
            IrOp::F32Compare { dst, op, a, b } => {
                self.binary_args(*a, *b, "a0", "a1");
                let (helper, test) = match op {
                    CompareOp::Eq => ("__eqsf2", "seqz"),
                    CompareOp::Ne => ("__nesf2", "snez"),
                    CompareOp::Lt => ("__ltsf2", "sltz"),
                    CompareOp::Gt => ("__gtsf2", "sgtz"),
                    CompareOp::Le => ("__lesf2", "sgtz"),
                    CompareOp::Ge => ("__gesf2", "sltz"),
                };
                self.line(&format!("call {helper}"));
                self.line(&format!("{test} a0, a0"));
                if matches!(op, CompareOp::Le | CompareOp::Ge) {
                    self.line("xori a0, a0, 1");
                }
                self.store_temp("a0", *dst);
            }
            IrOp::Call {
                dst,
                function,
                args,
            } => {
                for (i, arg) in args.iter().enumerate() {
                    self.load_temp(&format!("a{i}"), *arg);
                }
                self.line(&format!("call {}", symbol(*function)));
                if let Some(dst) = dst {
                    self.store_temp("a0", *dst);
                }
            }
            IrOp::Label(id) => {
                writeln!(self.out, "{}:", self.label(*id)).unwrap();
            }
            IrOp::Jump(id) => self.line(&format!("j {}", self.label(*id))),
            IrOp::Branch {
                cond,
                target,
                if_zero,
            } => {
                self.load_temp("t0", *cond);
                // Use a nearby conditional branch followed by a wider-range
                // jump, so a large block cannot exceed the branch's 4 KiB reach.
                let skip = format!(".Lwat_fn{}_skip_{}", self.func.id, self.out.len());
                let branch = if *if_zero { "bnez" } else { "beqz" };
                self.line(&format!("{branch} t0, {skip}"));
                self.line(&format!("j {}", self.label(*target)));
                writeln!(self.out, "{skip}:").unwrap();
            }
            IrOp::Return(src) => {
                if let Some(src) = src {
                    self.load_temp("a0", *src);
                }
                if !last {
                    self.line(&format!("j .Lwat_fn{}_ret", self.func.id));
                }
            }
        }
    }

    fn emit(mut self) -> String {
        let sym = symbol(self.func.id);
        self.line(".text");
        self.line(".p2align 2");
        self.line(&format!(".type {sym}, @function"));
        writeln!(self.out, "{sym}:").unwrap();
        self.prologue();
        for (i, instr) in self.func.code.iter().enumerate() {
            self.line(&format!("# {}", format_op(&instr.op)));
            self.instr(instr, i + 1 == self.func.code.len());
        }
        writeln!(self.out, ".Lwat_fn{}_ret:", self.func.id).unwrap();
        self.epilogue();
        self.line(&format!(".size {sym}, .-{sym}"));
        self.out.push('\n');
        self.out
    }
}

pub fn emit(module: &IrModule) -> Result<String, Diagnostic> {
    check_ir(module)?;
    let mut out = String::from(
        "# generated by wat2rv: RV32IM + libgcc, integer instructions only\n    .option norvc\n\n",
    );
    for func in &module.funcs {
        out.push_str(
            &Emitter {
                func,
                frame: Frame::new(func)?,
                out: String::new(),
            }
            .emit(),
        );
    }
    out.push_str("    .section .rodata\n    .p2align 2\n");
    let exports: Vec<_> = module.funcs.iter().filter(|f| f.export.is_some()).collect();
    for func in &exports {
        writeln!(out, ".Lwat_export_name{}:", func.id).unwrap();
        // Bytes avoid assembler escapes, quoting, and symbol-name collisions.
        let mut bytes = func.export.as_ref().unwrap().as_bytes().to_vec();
        bytes.push(0);
        for chunk in bytes.chunks(16) {
            let values = chunk
                .iter()
                .map(u8::to_string)
                .collect::<Vec<_>>()
                .join(", ");
            writeln!(out, "    .byte {values}").unwrap();
        }
    }
    writeln!(
        out,
        "    .p2align 2\n    .globl wat_export_count\nwat_export_count:\n    .word {}",
        exports.len()
    )
    .unwrap();
    out.push_str("    .globl wat_exports\nwat_exports:\n");
    for func in exports {
        writeln!(
            out,
            "    .word .Lwat_export_name{}, {}, {}, {}",
            func.id,
            symbol(func.id),
            func.params.len(),
            usize::from(func.result.is_some())
        )
        .unwrap();
    }
    out.push_str("    .word 0, 0, 0, 0\n    .section .note.GNU-stack,\"\",@progbits\n");
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ins(op: Op) -> Node {
        Node::Instr(Instr {
            op,
            pos: Pos::default(),
        })
    }

    fn index(id: u32) -> Index {
        Index::Number(id)
    }

    fn block(
        kind: BlockKind,
        result: Option<ValType>,
        body: Vec<Node>,
        else_body: Option<Vec<Node>>,
    ) -> Node {
        Node::Block(Block {
            kind,
            label: None,
            result,
            body,
            else_body,
            pos: Pos::default(),
        })
    }

    fn function(params: usize, result: Option<ValType>, body: Vec<Node>) -> Function {
        Function {
            name: None,
            export: Some("probe".into()),
            params: vec![
                Local {
                    name: None,
                    ty: ValType::I32,
                    pos: Pos::default()
                };
                params
            ],
            result,
            locals: vec![],
            body,
            pos: Pos::default(),
        }
    }

    // Execute integer IR independently of the assembly emitter. None catches
    // uninitialized merge temporaries instead of silently reading a zero slot.
    fn execute(module: &IrModule, function: usize, args: &[u32]) -> Option<u32> {
        let func = &module.funcs[function];
        let mut locals = args.to_vec();
        locals.resize(func.params.len() + func.locals.len(), 0);
        let mut temps = vec![None; func.ntemps];
        let read =
            |temps: &[Option<u32>], id: usize| temps[id].expect("uninitialized IR temporary");
        let labels: std::collections::BTreeMap<_, _> = func
            .code
            .iter()
            .enumerate()
            .filter_map(|(pc, instr)| {
                if let IrOp::Label(label) = instr.op {
                    Some((label, pc))
                } else {
                    None
                }
            })
            .collect();
        let mut pc = 0;
        for _ in 0..10_000 {
            match &func.code[pc].op {
                IrOp::Const { dst, bits, .. } => temps[*dst] = Some(*bits),
                IrOp::LocalGet { dst, local } => temps[*dst] = Some(locals[*local]),
                IrOp::LocalSet { local, src } => locals[*local] = read(&temps, *src),
                IrOp::Move { dst, src } => temps[*dst] = Some(read(&temps, *src)),
                IrOp::I32Eqz { dst, src } => temps[*dst] = Some(u32::from(read(&temps, *src) == 0)),
                IrOp::I32Bin { dst, op, a, b } => {
                    let a = read(&temps, *a);
                    let b = read(&temps, *b);
                    temps[*dst] = Some(match op {
                        IntOp::Add => a.wrapping_add(b),
                        IntOp::Sub => a.wrapping_sub(b),
                        IntOp::Mul => a.wrapping_mul(b),
                        IntOp::Eq => u32::from(a == b),
                        IntOp::Ne => u32::from(a != b),
                        IntOp::LtS => u32::from((a as i32) < b as i32),
                        IntOp::GtS => u32::from((a as i32) > b as i32),
                        IntOp::LeS => u32::from((a as i32) <= b as i32),
                        IntOp::GeS => u32::from((a as i32) >= b as i32),
                    });
                }
                IrOp::Call {
                    dst,
                    function,
                    args,
                } => {
                    let args: Vec<_> = args.iter().map(|arg| read(&temps, *arg)).collect();
                    let result = execute(module, *function, &args);
                    if let Some(dst) = dst {
                        temps[*dst] = result;
                    }
                }
                IrOp::Return(src) => return src.map(|src| read(&temps, src)),
                IrOp::Label(_) => {}
                IrOp::Jump(label) => {
                    pc = labels[label];
                    continue;
                }
                IrOp::Branch {
                    cond,
                    target,
                    if_zero,
                } => {
                    if (read(&temps, *cond) == 0) == *if_zero {
                        pc = labels[target];
                        continue;
                    }
                }
                _ => panic!("floating-point execution belongs to the runtime integration tests"),
            }
            pc += 1;
        }
        panic!("IR execution did not terminate")
    }

    fn compile(func: Function) -> IrModule {
        lower(&Module { funcs: vec![func] }).unwrap()
    }

    #[test]
    fn br_if_preserves_its_result_on_the_untaken_path() {
        let ir = compile(function(
            1,
            Some(ValType::I32),
            vec![block(
                BlockKind::Block,
                Some(ValType::I32),
                vec![
                    ins(Op::I32Const(42)),
                    ins(Op::LocalGet(index(0))),
                    ins(Op::BrIf(index(0))),
                    ins(Op::I32Const(1)),
                    ins(Op::I32Bin(IntOp::Add)),
                ],
                None,
            )],
        ));
        assert_eq!(execute(&ir, 0, &[0]), Some(43));
        assert_eq!(execute(&ir, 0, &[1]), Some(42));
    }

    #[test]
    fn an_outer_branch_makes_its_destination_reachable() {
        let inner = block(
            BlockKind::If,
            None,
            vec![ins(Op::I32Const(17)), ins(Op::Br(index(1)))],
            Some(vec![ins(Op::I32Const(29)), ins(Op::Br(index(1)))]),
        );
        let ir = compile(function(
            1,
            Some(ValType::I32),
            vec![block(
                BlockKind::Block,
                Some(ValType::I32),
                vec![ins(Op::LocalGet(index(0))), inner, ins(Op::Drop)],
                None,
            )],
        ));
        assert_eq!(execute(&ir, 0, &[1]), Some(17));
        assert_eq!(execute(&ir, 0, &[0]), Some(29));
    }

    #[test]
    fn both_returning_arms_do_not_fabricate_a_fallthrough_value() {
        let ir = compile(function(
            1,
            Some(ValType::I32),
            vec![
                ins(Op::LocalGet(index(0))),
                block(
                    BlockKind::If,
                    Some(ValType::I32),
                    vec![ins(Op::I32Const(11)), ins(Op::Return)],
                    Some(vec![ins(Op::I32Const(22)), ins(Op::Return)]),
                ),
                ins(Op::Drop),
                ins(Op::I32Const(99)),
            ],
        ));
        assert_eq!(execute(&ir, 0, &[1]), Some(11));
        assert_eq!(execute(&ir, 0, &[0]), Some(22));
        assert!(
            !ir.funcs[0]
                .code
                .iter()
                .any(|i| matches!(i.op, IrOp::Const { bits: 99, .. }))
        );
    }

    #[test]
    fn loop_backedges_do_not_consume_the_loops_fallthrough_result() {
        let ir = compile(function(
            1,
            Some(ValType::I32),
            vec![block(
                BlockKind::Loop,
                Some(ValType::I32),
                vec![
                    ins(Op::LocalGet(index(0))),
                    ins(Op::I32Const(1)),
                    ins(Op::I32Bin(IntOp::Sub)),
                    ins(Op::LocalTee(index(0))),
                    ins(Op::BrIf(index(0))),
                    ins(Op::I32Const(42)),
                ],
                None,
            )],
        ));
        assert_eq!(execute(&ir, 0, &[3]), Some(42));
        assert_eq!(execute(&ir, 0, &[1]), Some(42));
    }

    #[test]
    fn loop_exit_reaches_the_outer_block() {
        let loop_body = vec![
            ins(Op::LocalGet(index(0))),
            ins(Op::I32Eqz),
            ins(Op::BrIf(index(1))),
            ins(Op::LocalGet(index(0))),
            ins(Op::I32Const(1)),
            ins(Op::I32Bin(IntOp::Sub)),
            ins(Op::LocalSet(index(0))),
            ins(Op::Br(index(0))),
        ];
        let ir = compile(function(
            1,
            Some(ValType::I32),
            vec![
                block(
                    BlockKind::Block,
                    None,
                    vec![block(BlockKind::Loop, None, loop_body, None)],
                    None,
                ),
                ins(Op::LocalGet(index(0))),
            ],
        ));
        assert_eq!(execute(&ir, 0, &[0]), Some(0));
        assert_eq!(execute(&ir, 0, &[5]), Some(0));
    }

    #[test]
    fn branches_to_the_implicit_function_label_return() {
        let ir = compile(function(
            1,
            Some(ValType::I32),
            vec![
                ins(Op::I32Const(42)),
                ins(Op::LocalGet(index(0))),
                ins(Op::BrIf(index(0))),
                ins(Op::Drop),
                ins(Op::I32Const(7)),
            ],
        ));
        assert_eq!(execute(&ir, 0, &[0]), Some(7));
        assert_eq!(execute(&ir, 0, &[1]), Some(42));
    }

    #[test]
    fn calls_keep_argument_order_and_caller_temporaries() {
        let mut callee = function(
            2,
            Some(ValType::I32),
            vec![
                ins(Op::LocalGet(index(0))),
                ins(Op::LocalGet(index(1))),
                ins(Op::I32Bin(IntOp::Sub)),
            ],
        );
        callee.export = None;
        let caller = function(
            0,
            Some(ValType::I32),
            vec![
                ins(Op::I32Const(100)),
                ins(Op::I32Const(8)),
                ins(Op::I32Const(3)),
                ins(Op::Call(index(0))),
                ins(Op::I32Bin(IntOp::Add)),
            ],
        );
        let ir = lower(&Module {
            funcs: vec![callee, caller],
        })
        .unwrap();
        assert_eq!(execute(&ir, 1, &[]), Some(105));
    }

    #[test]
    fn float_operations_remain_neutral_until_emission() {
        let func = function(
            0,
            Some(ValType::F32),
            vec![
                ins(Op::F32Const(0x3f800000)),
                ins(Op::F32Const(0x40000000)),
                ins(Op::F32Bin(FpBinOp::Mul)),
                ins(Op::F32Unary(FpUnaryOp::Neg)),
            ],
        );
        let ir = compile(func);
        let dump = dump_ir(&ir);
        assert!(dump.contains("f32.mul"));
        assert!(dump.contains("f32.neg"));
        assert!(!dump.contains("__mulsf3"));
        assert!(emit(&ir).unwrap().contains("call __mulsf3"));
    }

    #[test]
    fn abi_limit_is_an_emitter_constraint() {
        let ir = compile(function(9, None, vec![]));
        assert_eq!(emit(&ir).unwrap_err().phase, "emit");
    }

    #[test]
    fn malformed_ir_and_unresolved_indices_are_diagnostics() {
        let module = Module {
            funcs: vec![function(
                0,
                None,
                vec![ins(Op::Call(Index::Name("$f".into())))],
            )],
        };
        assert_eq!(lower(&module).unwrap_err().phase, "lower");
        let mut ir = compile(function(0, None, vec![]));
        ir.funcs[0].code.insert(
            0,
            IrInstr {
                op: IrOp::Jump(999),
                pos: Pos::default(),
            },
        );
        assert!(
            emit(&ir)
                .unwrap_err()
                .message
                .contains("undefined IR label")
        );
    }
}
