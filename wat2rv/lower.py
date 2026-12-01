"""Phase 5: stack code -> three-address IR.

We simulate the WebAssembly operand stack at compile time. Every push creates
a fresh temporary (t0, t1, ...); every operation pops its operand temporaries
and pushes a new one for its result. Control flow becomes labels and jumps.

A block/if with a result type gets one result temporary: every branch to the
block, and the normal fall-through, copy their value into it.
"""
from dataclasses import dataclass
from typing import Optional

from . import tree


class BackendError(Exception):
    """An error found while lowering or emitting (message plus source position)."""

    def __init__(self, message, pos=None):
        super().__init__(message)
        self.message = message
        self.pos = pos


# ---------------------------------------------------------------- IR nodes

@dataclass
class Const:            # dst = const VALUE   (VALUE is a 32-bit pattern)
    dst: int
    value: int

    def __str__(self):
        return f't{self.dst} = const 0x{self.value:08x}'


@dataclass
class GetLocal:         # dst = local[index]
    dst: int
    index: int

    def __str__(self):
        return f't{self.dst} = local[{self.index}]'


@dataclass
class SetLocal:         # local[index] = src
    index: int
    src: int

    def __str__(self):
        return f'local[{self.index}] = t{self.src}'


@dataclass
class Move:             # dst = src
    dst: int
    src: int

    def __str__(self):
        return f't{self.dst} = t{self.src}'


@dataclass
class Unary:            # dst = neg src | abs src   (sign-bit tricks, no call)
    dst: int
    op: str
    src: int

    def __str__(self):
        return f't{self.dst} = {self.op} t{self.src}'


@dataclass
class Binary:           # dst = a OP b, integer ops done inline
    dst: int
    op: str
    a: int
    b: int

    def __str__(self):
        return f't{self.dst} = {self.op} t{self.a}, t{self.b}'


@dataclass
class CmpZero:          # dst = (src COND 0) as 0/1; COND in eq ne lt le gt ge
    dst: int
    cond: str
    src: int

    def __str__(self):
        return f't{self.dst} = t{self.src} {self.cond} 0'


@dataclass
class Call:             # dst = call TARGET args   (dst is None for void calls)
    dst: Optional[int]
    target: str
    args: list

    def __str__(self):
        args = ', '.join(f't{a}' for a in self.args)
        text = f'call {self.target} {args}'.rstrip()
        return text if self.dst is None else f't{self.dst} = {text}'


@dataclass
class Label:
    name: str

    def __str__(self):
        return f'{self.name}:'


@dataclass
class Jump:
    target: str

    def __str__(self):
        return f'jump {self.target}'


@dataclass
class Branch:           # jump to target if cond is nonzero (or zero, if if_zero)
    cond: int
    target: str
    if_zero: bool = False

    def __str__(self):
        word = 'br_unless' if self.if_zero else 'br_if'
        return f'{word} t{self.cond}, {self.target}'


@dataclass
class Return:
    src: Optional[int]

    def __str__(self):
        return 'return' if self.src is None else f'return t{self.src}'


@dataclass
class IRFunc:
    symbol: str             # assembly symbol
    export: Optional[str]   # export name or None
    param_types: list
    local_types: list       # declared locals only (after the params)
    result: Optional[str]
    ntemps: int
    code: list

    @property
    def nparams(self):
        return len(self.param_types)

    @property
    def nlocals(self):      # params + declared locals: all live in frame slots
        return len(self.param_types) + len(self.local_types)


@dataclass
class IRModule:
    funcs: list


# ------------------------------------------------------------ f32 / i32 maps

F32_CALLS = {               # op -> libgcc routine
    'f32.add': '__addsf3',
    'f32.sub': '__subsf3',
    'f32.mul': '__mulsf3',
    'f32.div': '__divsf3',
}
F32_COMPARES = {            # op -> (libgcc routine, test on its result)
    'f32.eq': ('__eqsf2', 'eq'),
    'f32.ne': ('__nesf2', 'ne'),
    'f32.lt': ('__ltsf2', 'lt'),
    'f32.le': ('__lesf2', 'le'),
    'f32.gt': ('__gtsf2', 'gt'),
    'f32.ge': ('__gesf2', 'ge'),
}
I32_BINARY = {
    'i32.add': 'add', 'i32.sub': 'sub', 'i32.mul': 'mul',
    'i32.lt_s': 'lt_s', 'i32.eq': 'eq',
    'i32.ne': 'ne', 'i32.gt_s': 'gt_s', 'i32.le_s': 'le_s', 'i32.ge_s': 'ge_s',
}


def sanitize(name):
    """Make a name usable as an assembly symbol."""
    out = ''.join(c if (c.isalnum() or c == '_') else '_' for c in name)
    return out if out and not out[0].isdigit() else '_' + out


def function_symbol(func, index):
    if func.export:
        return sanitize(func.export)
    if func.name:
        return sanitize(func.name.lstrip('$'))
    return f'func{index}'


# ---------------------------------------------------------------- lowering

@dataclass
class Control:
    """An enclosing block/loop/if, as seen by br and br_if."""
    name: Optional[str]     # '$label' or None
    target: str             # IR label a branch jumps to
    result: Optional[int]   # temp that receives the branch value, if any


class FuncLowerer:
    def __init__(self, module, func, index, symbols):
        self.module = module
        self.func = func
        self.symbols = symbols
        self.index = index
        self.stack = []             # temps currently on the simulated stack
        self.ntemps = 0
        self.nlabels = 0
        self.code = []
        self.controls = []          # innermost last
        self.local_names = [p.name for p in func.params + func.locals]

    # -- small helpers
    def new_temp(self):
        self.ntemps += 1
        return self.ntemps - 1

    def push(self):
        t = self.new_temp()
        self.stack.append(t)
        return t

    def pop(self, pos=None):
        if not self.stack:
            raise BackendError('operand stack is empty', pos)
        return self.stack.pop()

    def new_label(self, word):
        self.nlabels += 1
        return f'{word}{self.nlabels}'

    def emit(self, node):
        self.code.append(node)

    # -- immediates: the checker stores the resolved number in Instr.idx;
    # hand-built trees may use an int in imm; as a last resort look the name up
    def local_index(self, instr):
        imm = instr.imm
        if instr.idx is not None:
            index = instr.idx
        elif isinstance(imm, int):
            index = imm
        elif imm in self.local_names:
            index = self.local_names.index(imm)
        else:
            raise BackendError(f'unknown local {imm}', instr.pos)
        if not 0 <= index < len(self.local_names):
            raise BackendError(f'local index {index} out of range', instr.pos)
        return index

    def callee(self, instr):
        imm = instr.imm
        if instr.idx is not None:
            index = instr.idx
        elif isinstance(imm, int):
            index = imm
        else:
            names = [f.name for f in self.module.funcs]
            if imm not in names:
                raise BackendError(f'unknown function {imm}', instr.pos)
            index = names.index(imm)
        if not 0 <= index < len(self.module.funcs):
            raise BackendError(f'function index {index} out of range', instr.pos)
        return self.module.funcs[index], self.symbols[index]

    def depth(self, instr):
        imm = instr.imm
        if instr.idx is not None:
            return instr.idx
        if isinstance(imm, int):
            return imm
        for depth, ctl in enumerate(reversed(self.controls)):
            if ctl.name == imm:
                return depth
        raise BackendError(f'unknown label {imm}', instr.pos)

    # -- the work
    def lower(self):
        reachable = self.body(self.func.body)
        if reachable:
            self.emit(Return(self.pop() if self.func.result else None))
        f = self.func
        return IRFunc(
            symbol=self.symbols[self.index], export=f.export,
            param_types=[p.type for p in f.params],
            local_types=[p.type for p in f.locals],
            result=f.result, ntemps=self.ntemps, code=self.code)

    def body(self, instrs):
        """Lower a list of instructions. Return False if control cannot
        reach the end (it ended in br or return)."""
        for item in instrs:
            if isinstance(item, tree.Block):
                self.block(item)
            elif not self.instr(item):
                return False
        return True

    def instr(self, ins):
        """Lower one plain instruction. Return False after br / return."""
        op = ins.op
        if op in ('i32.const', 'f32.const'):
            self.emit(Const(self.push(), ins.imm & 0xFFFFFFFF))
        elif op == 'local.get':
            self.emit(GetLocal(self.push(), self.local_index(ins)))
        elif op == 'local.set':
            self.emit(SetLocal(self.local_index(ins), self.pop(ins.pos)))
        elif op == 'local.tee':
            if not self.stack:
                raise BackendError('operand stack is empty', ins.pos)
            self.emit(SetLocal(self.local_index(ins), self.stack[-1]))
        elif op in F32_CALLS:
            b, a = self.pop(ins.pos), self.pop(ins.pos)
            self.emit(Call(self.push(), F32_CALLS[op], [a, b]))
        elif op in F32_COMPARES:
            b, a = self.pop(ins.pos), self.pop(ins.pos)
            routine, cond = F32_COMPARES[op]
            raw = self.new_temp()
            self.emit(Call(raw, routine, [a, b]))
            self.emit(CmpZero(self.push(), cond, raw))
        elif op in ('f32.neg', 'f32.abs'):
            a = self.pop(ins.pos)
            self.emit(Unary(self.push(), op[4:], a))
        elif op in I32_BINARY:
            b, a = self.pop(ins.pos), self.pop(ins.pos)
            self.emit(Binary(self.push(), I32_BINARY[op], a, b))
        elif op == 'i32.eqz':
            a = self.pop(ins.pos)
            self.emit(CmpZero(self.push(), 'eq', a))
        elif op == 'drop':
            self.pop(ins.pos)
        elif op == 'nop':
            pass
        elif op == 'call':
            func, symbol = self.callee(ins)
            args = [self.pop(ins.pos) for _ in func.params][::-1]
            dst = self.push() if func.result else None
            self.emit(Call(dst, symbol, args))
        elif op == 'return':
            self.emit(Return(self.pop(ins.pos) if self.func.result else None))
            return False
        elif op in ('br', 'br_if'):
            return self.branch(ins)
        else:
            raise BackendError(f'instruction {op} is not supported', ins.pos)
        return True

    def branch(self, ins):
        is_if = ins.op == 'br_if'
        cond = self.pop(ins.pos) if is_if else None
        depth = self.depth(ins)
        if depth == len(self.controls):      # branch to the function body: return
            value = None
            if self.func.result:
                if not self.stack:
                    raise BackendError('operand stack is empty', ins.pos)
                value = self.stack[-1] if is_if else self.pop(ins.pos)
            if not is_if:
                self.emit(Return(value))
                return False
            skip = self.new_label('skip')
            self.emit(Branch(cond, skip, if_zero=True))
            self.emit(Return(value))
            self.emit(Label(skip))
            return True
        if depth > len(self.controls):
            raise BackendError(f'branch depth {depth} out of range', ins.pos)
        ctl = self.controls[-1 - depth]
        if ctl.result is not None:           # carry the block's result value
            if not self.stack:
                raise BackendError('operand stack is empty', ins.pos)
            value = self.stack[-1] if is_if else self.pop(ins.pos)
            self.emit(Move(ctl.result, value))
        if is_if:
            self.emit(Branch(cond, ctl.target))
            return True
        self.emit(Jump(ctl.target))
        return False

    def finish_arm(self, arm_reachable, entry, result):
        """End of a block arm: move its value into the result temp, then
        drop everything the arm left on the stack."""
        if arm_reachable and result is not None:
            self.emit(Move(result, self.pop()))
        del self.stack[entry:]

    def block(self, b):
        result = self.new_temp() if b.result else None
        end = self.new_label('end')
        if b.kind == 'if':
            cond = self.pop(b.pos)
            else_label = self.new_label('else')
            self.emit(Branch(cond, else_label, if_zero=True))
        entry = len(self.stack)
        if b.kind == 'loop':
            start = self.new_label('loop')
            self.emit(Label(start))
            self.controls.append(Control(b.label, start, None))
        else:
            self.controls.append(Control(b.label, end, result))
        reachable = self.body(b.body)
        self.finish_arm(reachable, entry, result)
        if b.kind == 'if':
            if b.else_body is not None:
                self.emit(Jump(end))
            self.emit(Label(else_label))
            if b.else_body is not None:
                reachable = self.body(b.else_body)
                self.finish_arm(reachable, entry, result)
        self.controls.pop()
        if b.kind != 'loop':
            self.emit(Label(end))
        if result is not None:
            self.stack.append(result)


def lower_module(module):
    symbols = [function_symbol(f, i) for i, f in enumerate(module.funcs)]
    return IRModule([FuncLowerer(module, f, i, symbols).lower()
                     for i, f in enumerate(module.funcs)])


# ----------------------------------------------------------------- printer

def format_ir(irmod):
    lines = []
    for f in irmod.funcs:
        params = ', '.join(f.param_types)
        result = f' -> {f.result}' if f.result else ''
        export = f'   ; export "{f.export}"' if f.export else ''
        lines.append(f'func {f.symbol}({params}){result}{export}')
        if f.local_types:
            lines.append(f'  ; locals: {", ".join(f.local_types)} '
                         f'(local[{f.nparams}]...)')
        for node in f.code:
            indent = '  ' if isinstance(node, Label) else '    '
            lines.append(indent + str(node))
        lines.append('')
    return '\n'.join(lines)
