//! WAT reader and the compiler's own symbol/type/control validator.
//!
//! `wast` only supplies lexical analysis, text parsing and literal decoding.
//! We neither resolve nor encode its AST: all supported nodes are translated
//! into `model`, and validation below belongs to this compiler.

use crate::model::*;
use std::collections::HashMap;
use std::fmt::Write;
use wast::core::{self as wat, Instruction as WInstr};
use wast::lexer::{Lexer, Token, TokenKind};
use wast::parser::{self, ParseBuffer};
use wast::token::{Id, Span};

const MAX_NESTING: usize = 256;

fn position(source: &str, span: Span) -> Pos {
    let (line, column) = span.linecol_in(source);
    Pos {
        line: line + 1,
        column: column + 1,
    }
}

fn wat_error(source: &str, phase: &'static str, error: wast::Error) -> Diagnostic {
    Diagnostic::new(phase, position(source, error.span()), error.message())
}

fn name(id: Id<'_>) -> String {
    format!("${}", id.name())
}

fn index(source: &str, idx: &wast::token::Index<'_>) -> Result<Index, Diagnostic> {
    Ok(match idx {
        wast::token::Index::Num(n, span) => {
            // wast's unsigned integer parser also accepts an explicit `+`.
            // Textual local/function/label indices in this subset are unsigned.
            if source[span.offset()..].starts_with(['+', '-']) {
                return Err(Diagnostic::new(
                    "sintaxis",
                    position(source, *span),
                    "an index must be an unsigned integer without a sign",
                ));
            }
            Index::Number(*n)
        }
        wast::token::Index::Id(id) => Index::Name(name(*id)),
    })
}

fn valtype(ty: &wat::ValType<'_>, pos: Pos) -> Result<ValType, Diagnostic> {
    match ty {
        wat::ValType::I32 => Ok(ValType::I32),
        wat::ValType::F32 => Ok(ValType::F32),
        _ => Err(Diagnostic::new(
            "sintaxis",
            pos,
            "unsupported type: only i32 and f32 are supported",
        )),
    }
}

fn result_type(
    ty: &wat::TypeUse<'_, wat::FunctionType<'_>>,
    pos: Pos,
    block: bool,
) -> Result<Option<ValType>, Diagnostic> {
    if ty.index.is_some() {
        return Err(Diagnostic::new(
            "sintaxis",
            pos,
            "explicit type references are outside the subset",
        ));
    }
    let Some(inline) = &ty.inline else {
        return Ok(None);
    };
    if block && !inline.params.is_empty() {
        return Err(Diagnostic::new(
            "sintaxis",
            pos,
            "block parameters are outside the subset",
        ));
    }
    if inline.results.len() > 1 {
        return Err(Diagnostic::new(
            "sintaxis",
            pos,
            "at most one result is supported",
        ));
    }
    inline
        .results
        .first()
        .map(|ty| valtype(ty, pos))
        .transpose()
}

/// Read one explicit `(module ...)`, retaining symbolic `$` names until validation.
/// When requested, the second result lists significant tokens with 1-based spans.
pub fn parse(source: &str, show_tokens: bool) -> Result<(Module, String), Diagnostic> {
    let mut tokens = Vec::new();
    let mut listing = String::new();
    for token in Lexer::new(source).iter(0) {
        let token = token.map_err(|e| wat_error(source, "lexico", e))?;
        if matches!(
            token.kind,
            TokenKind::Whitespace | TokenKind::LineComment | TokenKind::BlockComment
        ) {
            continue;
        }
        let pos = position(source, Span::from_offset(token.offset));
        // ParseBuffer normally skips unregistered annotations. Reject them here
        // so semantic metadata cannot disappear silently from the input.
        if token.kind == TokenKind::Annotation {
            if token.src(source) == "@" {
                return Err(Diagnostic::new("lexico", pos, "invalid character '@'"));
            }
            return Err(Diagnostic::new(
                "sintaxis",
                pos,
                "annotations are outside the subset",
            ));
        }
        if token.kind == TokenKind::Reserved {
            return Err(Diagnostic::new(
                "lexico",
                pos,
                format!("invalid token {:?}", token.src(source)),
            ));
        }
        if show_tokens {
            let kind = match token.kind {
                TokenKind::LParen => "LPAREN",
                TokenKind::RParen => "RPAREN",
                TokenKind::Keyword => "KEYWORD",
                TokenKind::Id => "ID",
                TokenKind::String => "STRING",
                TokenKind::Integer(_) | TokenKind::Float(_) => "NUMBER",
                _ => unreachable!(),
            };
            let _ = writeln!(listing, "{pos:>7}  {kind:<8} {}", token.src(source));
        }
        tokens.push(token);
    }
    if tokens.first().map(|t| t.kind) != Some(TokenKind::LParen)
        || tokens.get(1).map(|t| t.src(source)) != Some("module")
    {
        let pos = tokens.first().map_or(Pos { line: 1, column: 1 }, |t| {
            position(source, Span::from_offset(t.offset))
        });
        return Err(Diagnostic::new(
            "sintaxis",
            pos,
            "expected an explicit (module ...)",
        ));
    }
    if show_tokens {
        let _ = writeln!(
            listing,
            "{:>7}  EOF",
            position(source, Span::from_offset(source.len()))
        );
    }
    let mut buffer = ParseBuffer::new(source).map_err(|e| wat_error(source, "lexico", e))?;
    buffer.track_instr_spans(true);
    let parsed =
        parser::parse::<wast::Wat<'_>>(&buffer).map_err(|e| wat_error(source, "sintaxis", e))?;
    let wast::Wat::Module(module) = parsed else {
        return Err(Diagnostic::new(
            "sintaxis",
            Pos { line: 1, column: 1 },
            "components are outside the subset",
        ));
    };
    let module_pos = position(source, module.span);
    let wat::ModuleKind::Text(fields) = module.kind else {
        return Err(Diagnostic::new(
            "sintaxis",
            module_pos,
            "binary modules are outside the subset",
        ));
    };
    // Keep field positions even for unsupported declarations, which do not all
    // carry a common span in wast's AST.
    let mut depth = 0_usize;
    let mut field_positions = Vec::new();
    for pair in tokens.windows(2) {
        match pair[0].kind {
            TokenKind::LParen => {
                if depth == 1 {
                    field_positions.push(position(source, Span::from_offset(pair[1].offset)));
                }
                depth += 1;
            }
            TokenKind::RParen => depth = depth.saturating_sub(1),
            _ => {}
        }
    }
    let mut result = Module::default();
    for (i, field) in fields.into_iter().enumerate() {
        let pos = field_positions.get(i).copied().unwrap_or(module_pos);
        let wat::ModuleField::Func(func) = field else {
            return Err(Diagnostic::new(
                "sintaxis",
                pos,
                "unsupported module declaration: only functions are supported",
            ));
        };
        result.funcs.push(convert_function(source, &tokens, func)?);
    }
    Ok((result, listing))
}

// wast stores parameter/local IDs but not the spans of anonymous declarations.
// Recover declaration token positions from the original function header.
fn declaration_positions(source: &str, tokens: &[Token], start: usize) -> (Vec<Pos>, Vec<Pos>) {
    let mut params = Vec::new();
    let mut locals = Vec::new();
    let mut depth = 0_usize;
    let mut kind = None;
    let mut expect_group = false;
    for token in tokens.iter().filter(|t| t.offset > start) {
        match token.kind {
            TokenKind::LParen => {
                depth += 1;
                expect_group = depth == 1;
            }
            TokenKind::RParen => {
                if depth == 0 {
                    break;
                }
                depth -= 1;
                if depth == 0 {
                    kind = None;
                }
            }
            _ if expect_group => {
                kind = match token.src(source) {
                    "param" => Some(true),
                    "local" => Some(false),
                    _ => None,
                };
                expect_group = false;
            }
            TokenKind::Keyword if depth == 1 && kind.is_some() => {
                let pos = position(source, Span::from_offset(token.offset));
                if kind == Some(true) {
                    params.push(pos);
                } else {
                    locals.push(pos);
                }
            }
            _ => {}
        }
    }
    (params, locals)
}

fn convert_function(
    source: &str,
    tokens: &[Token],
    func: wat::Func<'_>,
) -> Result<Function, Diagnostic> {
    let pos = position(source, func.span);
    if func.exports.names.len() > 1 {
        return Err(Diagnostic::new(
            "sintaxis",
            pos,
            "a function can have at most one export",
        ));
    }
    let result = result_type(&func.ty, pos, false)?;
    let (param_positions, local_positions) =
        declaration_positions(source, tokens, func.span.offset());
    let mut params = Vec::new();
    if let Some(ty) = &func.ty.inline {
        for (i, (id, _, ty)) in ty.params.iter().enumerate() {
            let pos = id
                .map(|id| position(source, id.span()))
                .unwrap_or_else(|| param_positions.get(i).copied().unwrap_or(pos));
            params.push(Local {
                name: id.map(name),
                ty: valtype(ty, pos)?,
                pos,
            });
        }
    }
    let wat::FuncKind::Inline { locals, expression } = func.kind else {
        return Err(Diagnostic::new(
            "sintaxis",
            pos,
            "imports are outside the subset",
        ));
    };
    let mut converted_locals = Vec::new();
    for (i, local) in locals.iter().enumerate() {
        let pos = local
            .id
            .map(|id| position(source, id.span()))
            .unwrap_or_else(|| local_positions.get(i).copied().unwrap_or(pos));
        converted_locals.push(Local {
            name: local.id.map(name),
            ty: valtype(&local.ty, pos)?,
            pos,
        });
    }
    let body = convert_expression(source, &expression, pos)?;
    Ok(Function {
        name: func.id.map(name),
        export: func.exports.names.first().map(|s| (*s).to_owned()),
        params,
        result,
        locals: converted_locals,
        body,
        pos,
    })
}

struct OpenBlock {
    block: Block,
    in_else: bool,
}

fn append_node(root: &mut Vec<Node>, opened: &mut [OpenBlock], node: Node) {
    if let Some(last) = opened.last_mut() {
        if last.in_else {
            last.block
                .else_body
                .as_mut()
                .expect("else arm exists")
                .push(node);
        } else {
            last.block.body.push(node);
        }
    } else {
        root.push(node);
    }
}

fn check_end_label(label: Option<Id<'_>>, block: &Block, pos: Pos) -> Result<(), Diagnostic> {
    if let Some(label) = label
        && block.label.as_deref() != Some(name(label).as_str())
    {
        return Err(Diagnostic::new(
            "sintaxis",
            pos,
            "closing label does not match the block label",
        ));
    }
    Ok(())
}

fn convert_expression(
    source: &str,
    expression: &wat::Expression<'_>,
    fallback: Pos,
) -> Result<Vec<Node>, Diagnostic> {
    let mut root = Vec::new();
    let mut opened: Vec<OpenBlock> = Vec::new();
    for (i, instr) in expression.instrs.iter().enumerate() {
        let pos = expression
            .instr_spans
            .as_ref()
            .and_then(|spans| spans.get(i))
            .map_or(fallback, |s| position(source, *s));
        match instr {
            WInstr::block(ty) | WInstr::loop_(ty) | WInstr::if_(ty) => {
                if opened.len() >= MAX_NESTING {
                    return Err(Diagnostic::new(
                        "sintaxis",
                        pos,
                        format!("control nesting exceeds {MAX_NESTING}"),
                    ));
                }
                let kind = match instr {
                    WInstr::block(_) => BlockKind::Block,
                    WInstr::loop_(_) => BlockKind::Loop,
                    _ => BlockKind::If,
                };
                let result = result_type(&ty.ty, pos, true)?;
                opened.push(OpenBlock {
                    block: Block {
                        kind,
                        label: ty.label.map(name),
                        result,
                        body: Vec::new(),
                        else_body: None,
                        pos,
                    },
                    in_else: false,
                });
            }
            WInstr::else_(label) => {
                let Some(last) = opened.last_mut() else {
                    return Err(Diagnostic::new("sintaxis", pos, "else without an if"));
                };
                if last.block.kind != BlockKind::If || last.in_else {
                    return Err(Diagnostic::new(
                        "sintaxis",
                        pos,
                        "else without a matching if arm",
                    ));
                }
                check_end_label(*label, &last.block, pos)?;
                last.in_else = true;
                last.block.else_body = Some(Vec::new());
            }
            WInstr::end(label) => {
                let Some(last) = opened.pop() else {
                    return Err(Diagnostic::new(
                        "sintaxis",
                        pos,
                        "end without an enclosing block",
                    ));
                };
                check_end_label(*label, &last.block, pos)?;
                append_node(&mut root, &mut opened, Node::Block(last.block));
            }
            _ => append_node(
                &mut root,
                &mut opened,
                Node::Instr(Instr {
                    op: convert_op(source, instr, pos)?,
                    pos,
                }),
            ),
        }
    }
    if let Some(last) = opened.last() {
        return Err(Diagnostic::new(
            "sintaxis",
            last.block.pos,
            "block is missing its end",
        ));
    }
    Ok(root)
}

fn convert_op(source: &str, instr: &WInstr<'_>, pos: Pos) -> Result<Op, Diagnostic> {
    Ok(match instr {
        WInstr::i32_const(n) => Op::I32Const(*n as u32),
        WInstr::f32_const(n) => Op::F32Const(n.bits),
        WInstr::i32_add => Op::I32Bin(IntOp::Add),
        WInstr::i32_sub => Op::I32Bin(IntOp::Sub),
        WInstr::i32_mul => Op::I32Bin(IntOp::Mul),
        WInstr::i32_eq => Op::I32Bin(IntOp::Eq),
        WInstr::i32_ne => Op::I32Bin(IntOp::Ne),
        WInstr::i32_lt_s => Op::I32Bin(IntOp::LtS),
        WInstr::i32_gt_s => Op::I32Bin(IntOp::GtS),
        WInstr::i32_le_s => Op::I32Bin(IntOp::LeS),
        WInstr::i32_ge_s => Op::I32Bin(IntOp::GeS),
        WInstr::i32_eqz => Op::I32Eqz,
        WInstr::f32_add => Op::F32Bin(FpBinOp::Add),
        WInstr::f32_sub => Op::F32Bin(FpBinOp::Sub),
        WInstr::f32_mul => Op::F32Bin(FpBinOp::Mul),
        WInstr::f32_div => Op::F32Bin(FpBinOp::Div),
        WInstr::f32_neg => Op::F32Unary(FpUnaryOp::Neg),
        WInstr::f32_abs => Op::F32Unary(FpUnaryOp::Abs),
        WInstr::f32_eq => Op::F32Compare(CompareOp::Eq),
        WInstr::f32_ne => Op::F32Compare(CompareOp::Ne),
        WInstr::f32_lt => Op::F32Compare(CompareOp::Lt),
        WInstr::f32_gt => Op::F32Compare(CompareOp::Gt),
        WInstr::f32_le => Op::F32Compare(CompareOp::Le),
        WInstr::f32_ge => Op::F32Compare(CompareOp::Ge),
        WInstr::local_get(idx) => Op::LocalGet(index(source, idx)?),
        WInstr::local_set(idx) => Op::LocalSet(index(source, idx)?),
        WInstr::local_tee(idx) => Op::LocalTee(index(source, idx)?),
        WInstr::call(idx) => Op::Call(index(source, idx)?),
        WInstr::br(idx) => Op::Br(index(source, idx)?),
        WInstr::br_if(idx) => Op::BrIf(index(source, idx)?),
        WInstr::return_ => Op::Return,
        WInstr::drop => Op::Drop,
        WInstr::nop => Op::Nop,
        _ => {
            return Err(Diagnostic::new(
                "sintaxis",
                pos,
                format!("unsupported instruction: {instr:?}"),
            ));
        }
    })
}

#[derive(Clone)]
struct Signature {
    name: Option<String>,
    params: Vec<ValType>,
    result: Option<ValType>,
}

struct Frame {
    label: Option<String>,
    branch_type: Option<ValType>,
    height: usize,
    unreachable: bool,
}

struct Checker<'a> {
    signatures: &'a [Signature],
    functions: &'a HashMap<String, u32>,
    local_names: HashMap<String, u32>,
    local_types: Vec<ValType>,
    result: Option<ValType>,
    stack: Vec<ValType>,
    frames: Vec<Frame>,
    trace: Option<String>,
}

/// Validate signatures, symbols, stack effects and structured control.
/// On success every instruction index is numeric. Errors leave the input intact.
pub fn validate(module: &mut Module, show_symbols: bool) -> Result<String, Diagnostic> {
    let mut functions = HashMap::new();
    let mut exports = HashMap::new();
    let mut signatures = Vec::new();
    let mut listing = String::new();
    if show_symbols {
        listing.push_str("Functions\n  index  name  export  params -> result\n");
    }
    // All signatures and local declarations are checked before any body.
    for (i, func) in module.funcs.iter().enumerate() {
        if func.params.len() > 8 {
            return Err(Diagnostic::new(
                "tipos",
                func.pos,
                "at most 8 parameters are supported by the RV32IM calling convention",
            ));
        }
        if let Some(name) = &func.name
            && functions.insert(name.clone(), i as u32).is_some()
        {
            return Err(Diagnostic::new(
                "simbolos",
                func.pos,
                format!("duplicate function {name}"),
            ));
        }
        if let Some(export) = &func.export
            && exports.insert(export.clone(), i).is_some()
        {
            return Err(Diagnostic::new(
                "simbolos",
                func.pos,
                format!("duplicate export {export:?}"),
            ));
        }
        let mut seen = HashMap::new();
        for local in func.params.iter().chain(&func.locals) {
            if let Some(name) = &local.name
                && seen.insert(name, ()).is_some()
            {
                return Err(Diagnostic::new(
                    "simbolos",
                    local.pos,
                    format!("duplicate local {name}"),
                ));
            }
        }
        if show_symbols {
            let params = func
                .params
                .iter()
                .map(|p| p.ty.to_string())
                .collect::<Vec<_>>()
                .join(", ");
            let _ = writeln!(
                listing,
                "  {i}  {}  {:?}  ({params}) -> {}",
                func.name.as_deref().unwrap_or("-"),
                func.export,
                type_text(func.result)
            );
        }
        signatures.push(Signature {
            name: func.name.clone(),
            params: func.params.iter().map(|p| p.ty).collect(),
            result: func.result,
        });
    }
    let mut resolved = module.clone();
    for (i, func) in resolved.funcs.iter_mut().enumerate() {
        let mut checker = Checker {
            signatures: &signatures,
            functions: &functions,
            local_names: HashMap::new(),
            local_types: Vec::new(),
            result: func.result,
            stack: Vec::new(),
            frames: vec![Frame {
                label: None,
                branch_type: func.result,
                height: 0,
                unreachable: false,
            }],
            trace: show_symbols.then(String::new),
        };
        if show_symbols {
            let _ = writeln!(
                listing,
                "\nFunction {}: locals",
                func.name.clone().unwrap_or_else(|| format!("#{i}"))
            );
        }
        for (n, local) in func.params.iter().chain(&func.locals).enumerate() {
            if let Some(name) = &local.name {
                checker.local_names.insert(name.clone(), n as u32);
            }
            checker.local_types.push(local.ty);
            if show_symbols {
                let kind = if n < func.params.len() {
                    "param"
                } else {
                    "local"
                };
                let _ = writeln!(
                    listing,
                    "  {n}  {}  {kind}  {}  [{}]",
                    local.name.as_deref().unwrap_or("-"),
                    local.ty,
                    local.pos
                );
            }
        }
        checker.body(&mut func.body)?;
        let end = func.body.last().map_or(func.pos, Node::pos);
        checker.finish_frame(func.result, end, "function")?;
        checker.record(end, "end of function");
        if let Some(trace) = checker.trace {
            listing.push_str("Type stack after each instruction\n");
            listing.push_str(&trace);
        }
    }
    *module = resolved;
    Ok(listing)
}

fn type_text(ty: Option<ValType>) -> String {
    ty.map_or_else(|| "void".into(), |t| t.to_string())
}

impl Checker<'_> {
    fn record(&mut self, pos: Pos, text: &str) {
        if let Some(trace) = &mut self.trace {
            let stack = self
                .stack
                .iter()
                .map(ToString::to_string)
                .collect::<Vec<_>>()
                .join(" ");
            let frame = self.frames.last().expect("function frame");
            let _ = writeln!(
                trace,
                "  {pos}  {}{text}  [{stack}]{}",
                "  ".repeat(self.frames.len() - 1),
                if frame.unreachable {
                    " (unreachable)"
                } else {
                    ""
                }
            );
        }
    }

    fn pop_any(&mut self, pos: Pos, what: &str) -> Result<Option<ValType>, Diagnostic> {
        let frame = self.frames.last().expect("function frame");
        if self.stack.len() == frame.height {
            if frame.unreachable {
                return Ok(None);
            }
            return Err(Diagnostic::new(
                "tipos",
                pos,
                format!("stack underflow: {what} needs an operand"),
            ));
        }
        Ok(self.stack.pop())
    }

    fn pop(&mut self, want: ValType, pos: Pos, what: &str) -> Result<(), Diagnostic> {
        if let Some(got) = self.pop_any(pos, what)?
            && got != want
        {
            return Err(Diagnostic::new(
                "tipos",
                pos,
                format!("type mismatch: {what} expects {want} but found {got}"),
            ));
        }
        Ok(())
    }

    fn unreachable(&mut self) {
        let frame = self.frames.last_mut().expect("function frame");
        self.stack.truncate(frame.height);
        frame.unreachable = true;
    }

    fn finish_frame(
        &mut self,
        result: Option<ValType>,
        pos: Pos,
        what: &str,
    ) -> Result<(), Diagnostic> {
        if let Some(ty) = result {
            self.pop(ty, pos, what)?;
        }
        let height = self.frames.last().expect("function frame").height;
        if self.stack.len() != height {
            return Err(Diagnostic::new(
                "tipos",
                pos,
                format!("{what} leaves extra values on the stack"),
            ));
        }
        Ok(())
    }

    fn body(&mut self, nodes: &mut [Node]) -> Result<(), Diagnostic> {
        for node in nodes {
            match node {
                Node::Instr(instr) => self.instr(instr)?,
                Node::Block(block) => self.block(block)?,
            }
        }
        Ok(())
    }

    fn block(&mut self, block: &mut Block) -> Result<(), Diagnostic> {
        if self.frames.len() > MAX_NESTING {
            return Err(Diagnostic::new(
                "tipos",
                block.pos,
                format!("control nesting exceeds {MAX_NESTING}"),
            ));
        }
        if block.kind != BlockKind::If && block.else_body.is_some() {
            return Err(Diagnostic::new(
                "tipos",
                block.pos,
                "only if may have an else arm",
            ));
        }
        if block.kind == BlockKind::If {
            self.pop(ValType::I32, block.pos, "if")?;
        }
        self.frames.push(Frame {
            label: block.label.clone(),
            branch_type: if block.kind == BlockKind::Loop {
                None
            } else {
                block.result
            },
            height: self.stack.len(),
            unreachable: false,
        });
        let head = format!(
            "{} {} -> {}",
            block_text(block.kind),
            block.label.as_deref().unwrap_or(""),
            type_text(block.result)
        );
        self.record(block.pos, &head);
        self.body(&mut block.body)?;
        let end = block.body.last().map_or(block.pos, Node::pos);
        self.finish_frame(block.result, end, block_text(block.kind))?;
        if block.kind == BlockKind::If {
            if let Some(else_body) = &mut block.else_body {
                self.frames.last_mut().expect("if frame").unreachable = false;
                self.record(block.pos, "else");
                self.body(else_body)?;
                let end = else_body.last().map_or(block.pos, Node::pos);
                self.finish_frame(block.result, end, "else branch")?;
            } else if block.result.is_some() {
                return Err(Diagnostic::new(
                    "tipos",
                    block.pos,
                    "if with a result needs an else branch",
                ));
            }
        }
        self.frames.pop();
        self.stack.extend(block.result);
        self.record(block.pos, "end");
        Ok(())
    }

    fn local(&self, idx: &Index, pos: Pos) -> Result<u32, Diagnostic> {
        match idx {
            Index::Number(n) if (*n as usize) < self.local_types.len() => Ok(*n),
            Index::Name(name) => self.local_names.get(name).copied().ok_or_else(|| {
                Diagnostic::new("simbolos", pos, format!("undeclared local {name}"))
            }),
            _ => Err(Diagnostic::new(
                "simbolos",
                pos,
                format!("unknown local {idx}"),
            )),
        }
    }

    fn function(&self, idx: &Index, pos: Pos) -> Result<u32, Diagnostic> {
        match idx {
            Index::Number(n) if (*n as usize) < self.signatures.len() => Ok(*n),
            Index::Name(name) => self.functions.get(name).copied().ok_or_else(|| {
                Diagnostic::new("simbolos", pos, format!("unknown function {name}"))
            }),
            _ => Err(Diagnostic::new(
                "simbolos",
                pos,
                format!("unknown function {idx}"),
            )),
        }
    }

    fn label(&self, idx: &Index, pos: Pos) -> Result<u32, Diagnostic> {
        match idx {
            Index::Number(n) if (*n as usize) < self.frames.len() => Ok(*n),
            Index::Name(name) => self
                .frames
                .iter()
                .rev()
                .position(|frame| frame.label.as_ref() == Some(name))
                .map(|n| n as u32)
                .ok_or_else(|| Diagnostic::new("simbolos", pos, format!("unknown label {name}"))),
            _ => Err(Diagnostic::new(
                "simbolos",
                pos,
                format!("bad label depth {idx}"),
            )),
        }
    }

    fn instr(&mut self, instr: &mut Instr) -> Result<(), Diagnostic> {
        let text = op_text(&instr.op);
        let tee = matches!(&instr.op, Op::LocalTee(_));
        let conditional = matches!(&instr.op, Op::BrIf(_));
        let pos = instr.pos;
        match &mut instr.op {
            Op::I32Const(_) => self.stack.push(ValType::I32),
            Op::F32Const(_) => self.stack.push(ValType::F32),
            Op::I32Bin(_) => {
                self.pop(ValType::I32, pos, &text)?;
                self.pop(ValType::I32, pos, &text)?;
                self.stack.push(ValType::I32);
            }
            Op::I32Eqz => {
                self.pop(ValType::I32, pos, &text)?;
                self.stack.push(ValType::I32);
            }
            Op::F32Bin(_) => {
                self.pop(ValType::F32, pos, &text)?;
                self.pop(ValType::F32, pos, &text)?;
                self.stack.push(ValType::F32);
            }
            Op::F32Unary(_) => {
                self.pop(ValType::F32, pos, &text)?;
                self.stack.push(ValType::F32);
            }
            Op::F32Compare(_) => {
                self.pop(ValType::F32, pos, &text)?;
                self.pop(ValType::F32, pos, &text)?;
                self.stack.push(ValType::I32);
            }
            Op::LocalGet(idx) => {
                let n = self.local(idx, pos)?;
                *idx = Index::Number(n);
                self.stack.push(self.local_types[n as usize]);
            }
            Op::LocalSet(idx) | Op::LocalTee(idx) => {
                let n = self.local(idx, pos)?;
                *idx = Index::Number(n);
                let ty = self.local_types[n as usize];
                self.pop(ty, pos, &text)?;
                if tee {
                    self.stack.push(ty);
                }
            }
            Op::Call(idx) => {
                let n = self.function(idx, pos)?;
                *idx = Index::Number(n);
                let signature = &self.signatures[n as usize];
                let params = signature.params.clone();
                let result = signature.result;
                let what = format!(
                    "call {}",
                    signature.name.clone().unwrap_or_else(|| n.to_string())
                );
                for ty in params.into_iter().rev() {
                    self.pop(ty, pos, &what)?;
                }
                self.stack.extend(result);
            }
            Op::Br(idx) | Op::BrIf(idx) => {
                let depth = self.label(idx, pos)?;
                *idx = Index::Number(depth);
                let ty = self.frames[self.frames.len() - 1 - depth as usize].branch_type;
                if conditional {
                    self.pop(ValType::I32, pos, &text)?;
                }
                if let Some(ty) = ty {
                    self.pop(ty, pos, &text)?;
                }
                if conditional {
                    self.stack.extend(ty);
                } else {
                    self.unreachable();
                }
            }
            Op::Return => {
                if let Some(ty) = self.result {
                    self.pop(ty, pos, "return")?;
                }
                self.unreachable();
            }
            Op::Drop => {
                self.pop_any(pos, "drop")?;
            }
            Op::Nop => {}
        }
        let resolved = op_text(&instr.op);
        self.record(pos, if resolved == text { &text } else { &resolved });
        Ok(())
    }
}

fn block_text(kind: BlockKind) -> &'static str {
    match kind {
        BlockKind::Block => "block",
        BlockKind::Loop => "loop",
        BlockKind::If => "if",
    }
}

fn op_text(op: &Op) -> String {
    match op {
        Op::I32Const(n) => format!("i32.const {}", *n as i32),
        Op::F32Const(n) => format!("f32.const 0x{n:08x} ({})", f32::from_bits(*n)),
        Op::I32Bin(op) => format!(
            "i32.{}",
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
        ),
        Op::I32Eqz => "i32.eqz".into(),
        Op::F32Bin(op) => format!(
            "f32.{}",
            match op {
                FpBinOp::Add => "add",
                FpBinOp::Sub => "sub",
                FpBinOp::Mul => "mul",
                FpBinOp::Div => "div",
            }
        ),
        Op::F32Unary(op) => format!(
            "f32.{}",
            match op {
                FpUnaryOp::Neg => "neg",
                FpUnaryOp::Abs => "abs",
            }
        ),
        Op::F32Compare(op) => format!(
            "f32.{}",
            match op {
                CompareOp::Eq => "eq",
                CompareOp::Ne => "ne",
                CompareOp::Lt => "lt",
                CompareOp::Gt => "gt",
                CompareOp::Le => "le",
                CompareOp::Ge => "ge",
            }
        ),
        Op::LocalGet(idx) => format!("local.get {idx}"),
        Op::LocalSet(idx) => format!("local.set {idx}"),
        Op::LocalTee(idx) => format!("local.tee {idx}"),
        Op::Call(idx) => format!("call {idx}"),
        Op::Br(idx) => format!("br {idx}"),
        Op::BrIf(idx) => format!("br_if {idx}"),
        Op::Return => "return".into(),
        Op::Drop => "drop".into(),
        Op::Nop => "nop".into(),
    }
}

/// Print the owned syntax tree without mutating it or interpreting float bits.
pub fn tree(module: &Module) -> String {
    fn body(nodes: &[Node], depth: usize, out: &mut String) {
        let pad = "  ".repeat(depth);
        for node in nodes {
            match node {
                Node::Instr(instr) => {
                    let _ = writeln!(out, "{pad}{}  [{}]", op_text(&instr.op), instr.pos);
                }
                Node::Block(block) => {
                    let _ = writeln!(
                        out,
                        "{pad}{} {} (result {})  [{}]",
                        block_text(block.kind),
                        block.label.as_deref().unwrap_or(""),
                        type_text(block.result),
                        block.pos
                    );
                    body(&block.body, depth + 1, out);
                    if let Some(else_body) = &block.else_body {
                        let _ = writeln!(out, "{pad}else");
                        body(else_body, depth + 1, out);
                    }
                    let _ = writeln!(out, "{pad}end");
                }
            }
        }
    }
    let mut out = String::from("Module\n");
    for (i, func) in module.funcs.iter().enumerate() {
        let _ = writeln!(
            out,
            "  Func {}  export {:?}  [{}]",
            func.name.clone().unwrap_or_else(|| format!("#{i}")),
            func.export,
            func.pos
        );
        for local in &func.params {
            let _ = writeln!(
                out,
                "    param {} {}  [{}]",
                local.name.as_deref().unwrap_or("-"),
                local.ty,
                local.pos
            );
        }
        let _ = writeln!(out, "    result {}", type_text(func.result));
        for local in &func.locals {
            let _ = writeln!(
                out,
                "    local {} {}  [{}]",
                local.name.as_deref().unwrap_or("-"),
                local.ty,
                local.pos
            );
        }
        body(&func.body, 2, &mut out);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn checked(source: &str) -> Module {
        let (mut module, _) = parse(source, false).unwrap();
        validate(&mut module, false).unwrap();
        module
    }

    fn error(source: &str) -> Diagnostic {
        match parse(source, false) {
            Err(e) => e,
            Ok((mut module, _)) => validate(&mut module, false).unwrap_err(),
        }
    }

    fn wrap(body: &str) -> String {
        format!("(module (func $f (param $a f32) (param $n i32) (result f32) {body}))")
    }

    fn all_numeric(nodes: &[Node]) {
        for node in nodes {
            match node {
                Node::Block(block) => {
                    all_numeric(&block.body);
                    if let Some(body) = &block.else_body {
                        all_numeric(body);
                    }
                }
                Node::Instr(instr) => match &instr.op {
                    Op::LocalGet(idx)
                    | Op::LocalSet(idx)
                    | Op::LocalTee(idx)
                    | Op::Call(idx)
                    | Op::Br(idx)
                    | Op::BrIf(idx) => assert!(matches!(idx, Index::Number(_))),
                    _ => {}
                },
            }
        }
    }

    #[test]
    fn four_valid_examples_and_numeric_resolution() {
        for source in [
            include_str!("../examples/area.wat"),
            include_str!("../examples/horner.wat"),
            include_str!("../examples/average.wat"),
            include_str!("../examples/dist2.wat"),
        ] {
            let module = checked(source);
            for func in &module.funcs {
                all_numeric(&func.body);
            }
        }
    }

    #[test]
    fn four_error_examples_have_distinct_phases_and_positions() {
        for (source, phase, pos) in [
            (
                include_str!("../examples/err_lex.wat"),
                "lexico",
                Pos {
                    line: 6,
                    column: 13,
                },
            ),
            (
                include_str!("../examples/err_syntax.wat"),
                "sintaxis",
                Pos {
                    line: 3,
                    column: 45,
                },
            ),
            (
                include_str!("../examples/err_type.wat"),
                "tipos",
                Pos { line: 6, column: 5 },
            ),
            (
                include_str!("../examples/err_symbol.wat"),
                "simbolos",
                Pos { line: 5, column: 5 },
            ),
        ] {
            let e = error(source);
            assert_eq!((e.phase, e.pos), (phase, pos), "{e}");
        }
    }

    #[test]
    fn flat_and_parenthesized_forms_preserve_order() {
        let flat = checked("(module (func (result i32) i32.const 9 i32.const 4 i32.sub))");
        let folded = checked("(module (func (result i32) (i32.sub (i32.const 9) (i32.const 4))))");
        let ops = |m: &Module| {
            m.funcs[0]
                .body
                .iter()
                .map(|n| match n {
                    Node::Instr(i) => i.op.clone(),
                    _ => panic!("unexpected block"),
                })
                .collect::<Vec<_>>()
        };
        assert_eq!(ops(&flat), ops(&folded));
        assert_eq!(
            ops(&flat),
            vec![Op::I32Const(9), Op::I32Const(4), Op::I32Bin(IntOp::Sub)]
        );
    }

    #[test]
    fn nested_control_and_names_are_retained_then_resolved() {
        let source = "(module (func $f (param $n i32) block $b loop $l local.get $n if $c br_if $b (i32.const 1) else br $l end $c end $l end $b))";
        let (mut module, _) = parse(source, false).unwrap();
        let Node::Block(block) = &module.funcs[0].body[0] else {
            panic!()
        };
        assert_eq!(block.label.as_deref(), Some("$b"));
        assert_eq!(module.funcs[0].name.as_deref(), Some("$f"));
        assert_eq!(module.funcs[0].params[0].name.as_deref(), Some("$n"));
        // Flat operands must precede their operation; use a parenthesized
        // branch in the corrected source to exercise the same control tree.
        assert_eq!(validate(&mut module, false).unwrap_err().phase, "tipos");
        let module = checked(&source.replace("br_if $b (i32.const 1)", "(br_if $b (i32.const 1))"));
        all_numeric(&module.funcs[0].body);
        let Node::Block(outer) = &module.funcs[0].body[0] else {
            panic!()
        };
        let Node::Block(inner) = &outer.body[0] else {
            panic!()
        };
        let Node::Block(if_) = &inner.body[1] else {
            panic!()
        };
        assert!(matches!(
            &if_.body[1],
            Node::Instr(Instr {
                op: Op::BrIf(Index::Number(2)),
                ..
            })
        ));
        assert!(matches!(
            &if_.else_body.as_ref().unwrap()[0],
            Node::Instr(Instr {
                op: Op::Br(Index::Number(1)),
                ..
            })
        ));
    }

    #[test]
    fn forward_and_recursive_calls_and_mixed_parameter_types() {
        let module = checked(
            "(module (func $a (result f32) i32.const 1 f32.const 2 call $b) (func $b (param $n i32) (param $x f32) (result f32) local.get $x))",
        );
        assert!(matches!(
            &module.funcs[0].body[2],
            Node::Instr(Instr {
                op: Op::Call(Index::Number(1)),
                ..
            })
        ));
        checked("(module (func $f (param i32) (result i32) local.get 0 call $f))");
        assert_eq!(error("(module (func call $missing))").phase, "simbolos");
        assert_eq!(error("(module (func (result f32) f32.const 1 i32.const 2 call 1) (func (param i32 f32) (result f32) local.get 1))").phase, "tipos");
    }

    #[test]
    fn symbols_reject_duplicates_and_bad_indices() {
        for source in [
            "(module (func $f) (func $f))",
            "(module (func (param $x i32) (local $x f32)))",
            "(module (func (export \"x\")) (func (export \"x\")))",
            "(module (func local.get 0))",
            "(module (func call 1))",
            "(module (func br 1))",
            "(module (func br $missing))",
        ] {
            assert_eq!(error(source).phase, "simbolos", "{source}");
        }
    }

    #[test]
    fn utf8_escapes_do_not_bypass_export_uniqueness() {
        let e = error(r#"(module (func (export "é")) (func (export "\c3\a9")))"#);
        assert_eq!(e.phase, "simbolos");
        assert!(e.message.contains("duplicate export"));
        assert!(parse(r#"(module (func (export "\ff")))"#, false).is_err());
        let module = checked(r#"(module (func (export "a\rb")))"#);
        assert_eq!(module.funcs[0].export.as_deref(), Some("a\rb"));
    }

    #[test]
    fn labels_shadow_and_disappear_outside_scope() {
        checked(
            "(module (func (result i32) block $x (result i32) block $x (result i32) i32.const 4 br $x end end))",
        );
        assert_eq!(
            error("(module (func block $x end br $x))").phase,
            "simbolos"
        );
        assert_eq!(error("(module (func block $x end $y))").phase, "sintaxis");
        assert_eq!(
            error("(module (func i32.const 1 if $x else $y end))").phase,
            "sintaxis"
        );
    }

    #[test]
    fn branches_have_distinct_loop_and_block_signatures() {
        checked(&wrap("local.get $a br 0"));
        checked(&wrap("block $b (result f32) f32.const 1 br $b end"));
        checked(&wrap("loop $l (result f32) br $l end"));
        assert_eq!(
            error(&wrap("block $b (result f32) br $b end")).phase,
            "tipos"
        );
        assert_eq!(
            error("(module (func (result i32) i32.const 4 block i32.const 1 i32.add end))").phase,
            "tipos"
        );
        checked(
            "(module (func (result i32) i32.const 4 block (result i32) i32.const 1 end i32.add))",
        );
    }

    #[test]
    fn conditional_branch_keeps_values_and_checks_continuation() {
        checked(&wrap(
            "block $b (result f32) local.get $a local.get $n br_if $b end",
        ));
        assert_eq!(
            error("(module (func (result i32) i32.const 7 i32.const 0 br_if 0 i32.add))").phase,
            "tipos"
        );
        assert_eq!(error(&wrap("local.get $a br_if 0")).phase, "tipos");
    }

    #[test]
    fn polymorphic_stack_still_checks_concrete_values_and_nested_frames() {
        checked(&wrap("local.get $a br 0 f32.add"));
        checked(&wrap("local.get $a return f32.add"));
        checked(&wrap("local.get $a return drop f32.neg"));
        assert_eq!(
            error(&wrap("local.get $a return i32.const 1 f32.neg")).phase,
            "tipos"
        );
        assert_eq!(
            error(&wrap("local.get $a return f32.const 1 f32.const 2")).phase,
            "tipos"
        );
        assert_eq!(
            error(&wrap("local.get $a return block f32.add end")).phase,
            "tipos"
        );
        assert_eq!(
            error(&wrap("local.get $a return local.get $bad")).phase,
            "simbolos"
        );
    }

    #[test]
    fn if_checks_both_arms_and_requires_i32_condition() {
        checked(&wrap(
            "local.get $n if (result f32) local.get $a else f32.const 2 end",
        ));
        checked(&wrap(
            "(if (result f32) (local.get $n) (then (f32.const 1)) (else (local.get $a)))",
        ));
        for body in [
            "f32.const 1 if end local.get $a",
            "local.get $n if (result f32) local.get $a end",
            "local.get $n if (result f32) local.get $a else local.get $n end",
        ] {
            assert_eq!(error(&wrap(body)).phase, "tipos");
        }
    }

    #[test]
    fn all_integer_ops_drop_nop_eqz_and_local_tee() {
        for op in [
            "add", "sub", "mul", "eq", "ne", "lt_s", "gt_s", "le_s", "ge_s",
        ] {
            checked(&format!(
                "(module (func (result i32) (i32.{op} (i32.const 1) (i32.const 2))))"
            ));
        }
        checked(
            "(module (func (result i32) (local $x i32) nop f32.const 1 drop i32.const 0 local.tee $x i32.eqz))",
        );
        assert_eq!(error("(module (func drop))").phase, "tipos");
        assert_eq!(
            error("(module (func (result i32) f32.const 0 i32.eqz))").phase,
            "tipos"
        );
    }

    #[test]
    fn float_operations_and_comparison_result_types() {
        for op in ["add", "sub", "mul", "div"] {
            checked(&format!(
                "(module (func (result f32) (f32.{op} (f32.const 1) (f32.const 2))))"
            ));
        }
        for op in ["eq", "ne", "lt", "gt", "le", "ge"] {
            checked(&format!(
                "(module (func (result i32) (f32.{op} (f32.const 1) (f32.const 2))))"
            ));
        }
        for op in ["abs", "neg"] {
            checked(&format!(
                "(module (func (result f32) (f32.{op} (f32.const 1))))"
            ));
        }
        assert_eq!(
            error(&wrap("local.get $a local.get $n f32.add")).phase,
            "tipos"
        );
    }

    #[test]
    fn unsupported_semantics_are_never_silently_ignored() {
        for source in [
            "(module (memory 1))",
            "(module (global i32 (i32.const 0)))",
            "(module (type (func)))",
            "(module (func (import \"m\" \"f\")))",
            "(module (import \"m\" \"f\" (func)))",
            "(module (func (type 0)))",
            "(module (func f32.const 1 f32.sqrt drop))",
            "(module (func (param i64)))",
            "(module (func (result i32 i32) i32.const 1 i32.const 2))",
            "(module (func block (param i32) end))",
            "(module (func block (type 0) end))",
            "(module (@unknown 1) (func))",
            "(module (func (@name \"f\")))",
            "(module (func (@metadata.code.branch_hint \"\\01\") (if (i32.const 1) (then))))",
            "(module (func unreachable))",
            "(module (func (export \"a\") (export \"b\")))",
        ] {
            assert_eq!(error(source).phase, "sintaxis", "{source}");
        }
    }

    #[test]
    fn parameter_limit_and_atomic_validation() {
        checked("(module (func (param i32 i32 i32 i32 f32 f32 f32 f32)))");
        assert_eq!(
            error("(module (func (param i32 i32 i32 i32 i32 i32 i32 i32 i32)))").phase,
            "tipos"
        );
        let (mut module, _) = parse(
            "(module (func (param $x i32) local.get $x local.set $missing))",
            false,
        )
        .unwrap();
        let before = module.clone();
        assert!(validate(&mut module, false).is_err());
        assert_eq!(module, before);
    }

    #[test]
    fn numeric_indices_cannot_have_explicit_signs() {
        for source in [
            "(module (func (param i32) (result i32) local.get +0))",
            "(module (func (param i32) i32.const 1 local.set +0))",
            "(module (func (param i32) (result i32) i32.const 1 local.tee +0))",
            "(module (func call +0))",
            "(module (func br +0))",
            "(module (func i32.const 0 br_if +0))",
        ] {
            assert_eq!(error(source).phase, "sintaxis", "{source}");
        }
    }

    #[test]
    fn literal_bits_and_wat_range_rules() {
        let module =
            checked("(module (func f32.const -0.0 drop f32.const nan:0x1 drop i32.const -1 drop))");
        assert!(matches!(
            module.funcs[0].body[0],
            Node::Instr(Instr {
                op: Op::F32Const(0x80000000),
                ..
            })
        ));
        assert!(matches!(
            module.funcs[0].body[2],
            Node::Instr(Instr {
                op: Op::F32Const(0x7f800001),
                ..
            })
        ));
        assert!(matches!(
            module.funcs[0].body[4],
            Node::Instr(Instr {
                op: Op::I32Const(0xffffffff),
                ..
            })
        ));
        for literal in ["3.5e38", "1e39", "0x1p128", "nan:0x0", "nan:0x800000"] {
            assert!(
                parse(
                    &format!("(module (func (result f32) f32.const {literal}))"),
                    false
                )
                .is_err(),
                "{literal}"
            );
        }
    }

    #[test]
    fn token_tree_and_symbol_dumps_are_readable_and_optional() {
        let source = include_str!("../examples/area.wat");
        let (mut module, tokens) = parse(source, true).unwrap();
        assert!(tokens.contains("2:1"));
        assert!(tokens.contains("KEYWORD"));
        assert!(tokens.contains("EOF"));
        let before = tree(&module);
        assert!(before.contains("local.get $r"));
        assert!(before.contains("0x40490fd0"));
        let symbols = validate(&mut module, true).unwrap();
        assert!(symbols.contains("$r"));
        assert!(symbols.contains("[f32 f32]"));
        assert!(tree(&module).contains("local.get 0"));
        assert_eq!(parse(source, false).unwrap().1, "");
        assert_eq!(validate(&mut module, false).unwrap(), "");
    }

    #[test]
    fn comments_and_dangling_control_have_positions() {
        checked("(module (; outer (; inner ;) ;) (func))");
        assert_eq!(error("(module\n (; open").phase, "lexico");
        assert_eq!(error("(module (func block))").phase, "sintaxis");
        assert_eq!(error("(module (func else))").phase, "sintaxis");
        assert_eq!(error("(module (func end))").phase, "sintaxis");
        let e = error("(module\n (func\n  local.get $missing))");
        assert_eq!(e.pos, Pos { line: 3, column: 3 });
    }
}
