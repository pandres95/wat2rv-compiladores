"""Phase 3, checker: symbol tables and type checking.

For every function it
  1. builds a symbol table: parameters and locals, by name and by index
     (parameters first, then locals, like WebAssembly numbers them);
     the functions of the module have their own table, by name and index;
  2. resolves every $name to a number and stores it in Instr.idx
     (the original text stays in Instr.imm, for printing):
        local.get/set/tee  -> local index
        call               -> function index
        br / br_if         -> label depth (0 = innermost enclosing block)
  3. runs the body on a stack of TYPES instead of values, instruction by
     instruction, exactly as WebAssembly validation does. Each instruction
     pops the types it consumes (they must match) and pushes the types it
     produces. The stack after each instruction is recorded in the trace.

After 'br', 'br_if' ... 'return' the code that follows is unreachable and the
stack is "polymorphic": it can supply any type. This is how the real
validation works, and wat2wasm accepts the same programs.

Errors are CompileError with the position of the instruction:
phase 'type' (mismatch, underflow, wrong result) or 'symbol' (unknown or
duplicate names, bad labels).
"""
from dataclasses import dataclass, field

from .dump import instr_text
from .errors import CompileError
from .tree import Block, Instr

I32, F32 = 'i32', 'f32'

# op -> (operand types, result types)
SIGNATURES = {
    'i32.const': ([], [I32]), 'f32.const': ([], [F32]),
    'i32.add': ([I32, I32], [I32]), 'i32.sub': ([I32, I32], [I32]),
    'i32.mul': ([I32, I32], [I32]), 'i32.lt_s': ([I32, I32], [I32]),
    'i32.eq': ([I32, I32], [I32]),
    'f32.add': ([F32, F32], [F32]), 'f32.sub': ([F32, F32], [F32]),
    'f32.mul': ([F32, F32], [F32]), 'f32.div': ([F32, F32], [F32]),
    'f32.neg': ([F32], [F32]), 'f32.abs': ([F32], [F32]),
    'f32.eq': ([F32, F32], [I32]), 'f32.ne': ([F32, F32], [I32]),
    'f32.lt': ([F32, F32], [I32]), 'f32.gt': ([F32, F32], [I32]),
    'f32.le': ([F32, F32], [I32]), 'f32.ge': ([F32, F32], [I32]),
}


@dataclass
class VarInfo:
    index: int
    name: str            # '$x' or None
    type: str
    kind: str            # 'param' | 'local'


@dataclass
class TraceEntry:
    pos: object
    text: str
    depth: int           # block nesting depth, for indenting
    stack: list          # types after the instruction ('?' = any type)


@dataclass
class FuncInfo:
    index: int
    name: str            # '$f' or None
    export: str
    params: list         # [type]
    result: str          # type or None
    vars: list = field(default_factory=list)      # [VarInfo], params then locals
    trace: list = field(default_factory=list)     # [TraceEntry]

    def label(self):
        return self.name or f'#{self.index}'


@dataclass
class Symbols:
    funcs: list = field(default_factory=list)     # [FuncInfo]

    def func_by_name(self, name):
        for f in self.funcs:
            if f.name == name:
                return f
        return None


@dataclass
class Frame:
    """One enclosing function / block / loop / if while checking."""
    kind: str
    label: str
    label_types: list    # types a branch to this label carries (loop: none)
    end_types: list      # types left on the stack when the frame ends
    height: int          # stack height when the frame started
    unreachable: bool = False


def err(pos, message, phase='type'):
    return CompileError(pos, message, phase)


def last_pos(body, fallback):
    return body[-1].pos if body else fallback


def check(module):
    """Check a tree.Module; fill Instr.idx; return the Symbols."""
    symbols = Symbols()
    seen_exports = {}
    # pass 1: every function signature, so calls can go forward
    for index, func in enumerate(module.funcs):
        info = FuncInfo(index, func.name, func.export, [p.type for p in func.params], func.result)
        if func.name and symbols.func_by_name(func.name):
            raise err(func.pos, f'duplicate function name {func.name}', 'symbol')
        if func.export is not None:
            if func.export in seen_exports:
                raise err(func.pos, f'duplicate export name "{func.export}"', 'symbol')
            seen_exports[func.export] = True
        seen = set()
        for i, p in enumerate(list(func.params) + list(func.locals)):
            if p.name:
                if p.name in seen:
                    raise err(p.pos, f'duplicate name {p.name} in function {info.label()}', 'symbol')
                seen.add(p.name)
            info.vars.append(VarInfo(i, p.name, p.type, 'param' if i < len(func.params) else 'local'))
        symbols.funcs.append(info)
    # pass 2: bodies
    for func, info in zip(module.funcs, symbols.funcs):
        FuncChecker(symbols, func, info).run()
    return symbols


class FuncChecker:
    def __init__(self, symbols, func, info):
        self.symbols = symbols
        self.func = func
        self.info = info
        self.stack = []
        self.frames = []

    # --- stack helpers -----------------------------------------------------

    def record(self, pos, text):
        shown = ['?' if t is None else t for t in self.stack]
        self.info.trace.append(TraceEntry(pos, text, len(self.frames) - 1, shown))

    def pop_operands(self, what, pos, types):
        """Pop operands of the given types (the last type is on top of the stack)."""
        frame = self.frames[-1]
        available = len(self.stack) - frame.height
        if available < len(types) and not frame.unreachable:
            raise err(pos, f"stack underflow: {what} needs {len(types)} operand(s) "
                           f"({', '.join(types)}) but the stack has {available}")
        for want in reversed(types):
            if len(self.stack) == frame.height:       # unreachable code: anything goes
                continue
            got = self.stack.pop()
            if got is not None and got != want:
                raise err(pos, f'type mismatch: {what} expects {want} but found {got}')

    def push(self, types):
        self.stack.extend(types)

    def make_unreachable(self):
        frame = self.frames[-1]
        del self.stack[frame.height:]
        frame.unreachable = True

    # --- names ----------------------------------------------------------------

    def find_var(self, instr):
        imm = instr.imm
        if isinstance(imm, int):
            if imm >= len(self.info.vars):
                raise err(instr.pos, f'unknown local {imm}: function {self.info.label()} '
                                     f'has {len(self.info.vars)} locals', 'symbol')
            return self.info.vars[imm]
        for v in self.info.vars:
            if v.name == imm:
                return v
        raise err(instr.pos, f'undeclared local {imm} in function {self.info.label()}', 'symbol')

    def find_func(self, instr):
        imm = instr.imm
        if isinstance(imm, int):
            if imm >= len(self.symbols.funcs):
                raise err(instr.pos, f'unknown function {imm}: the module has '
                                     f'{len(self.symbols.funcs)} functions', 'symbol')
            return self.symbols.funcs[imm]
        f = self.symbols.func_by_name(imm)
        if f is None:
            raise err(instr.pos, f'unknown function {imm}', 'symbol')
        return f

    def find_label(self, instr):
        """-> (depth, frame). Depth 0 is the innermost enclosing block."""
        imm = instr.imm
        if isinstance(imm, int):
            if imm >= len(self.frames):
                raise err(instr.pos, f'bad label: depth {imm} but only {len(self.frames)} '
                                     f'enclosing blocks (counting the function)', 'symbol')
            return imm, self.frames[-1 - imm]
        for depth, frame in enumerate(reversed(self.frames)):
            if frame.label == imm:
                return depth, frame
        raise err(instr.pos, f'unknown label {imm}', 'symbol')

    # --- walking the body -------------------------------------------------------

    def run(self):
        result = [self.func.result] if self.func.result else []
        self.frames.append(Frame('function', None, result, result, 0))
        self.check_body(self.func.body)
        self.end_frame(f'function {self.info.label()}', result,
                       last_pos(self.func.body, self.func.pos))
        self.record(last_pos(self.func.body, self.func.pos), 'end of function')

    def check_body(self, body):
        for node in body:
            if isinstance(node, Block):
                self.check_block(node)
            else:
                self.check_instr(node)

    def end_frame(self, what, types, pos):
        """The frame ends: its result types must be exactly on top of its stack."""
        frame = self.frames[-1]
        available = len(self.stack) - frame.height
        if available < len(types) and not frame.unreachable:
            raise err(pos, f"{what} should leave {', '.join(types)} on the stack "
                           f"but the stack has {available} value(s)")
        for want in reversed(types):
            if len(self.stack) == frame.height:
                continue
            got = self.stack.pop()
            if got is not None and got != want:
                raise err(pos, f'{what} should leave {want} on the stack but found {got}')
        if len(self.stack) > frame.height:
            extra = ', '.join('?' if t is None else t for t in self.stack[frame.height:])
            raise err(pos, f'{what} leaves extra value(s) on the stack: {extra}')

    def check_block(self, node):
        if node.kind == 'if':
            self.pop_operands("'if'", node.pos, [I32])
        results = [node.result] if node.result else []
        frame = Frame(node.kind, node.label, [] if node.kind == 'loop' else results,
                      results, len(self.stack))
        self.frames.append(frame)
        head = node.kind + (f' {node.label}' if node.label else '') + \
            (f' (result {node.result})' if node.result else '')
        self.record(node.pos, head)
        self.check_body(node.body)
        what = f"'{node.kind}'" + (f' {node.label}' if node.label else '')
        if node.kind == 'if':
            if node.else_body is None and results:
                raise err(node.pos, f"'if' with a result needs an 'else' branch")
            self.end_frame(what, results, last_pos(node.body, node.pos))
            if node.else_body is not None:
                frame.unreachable = False
                self.record(node.pos, 'else')
                self.check_body(node.else_body)
                self.end_frame(what + ' (else branch)', results,
                               last_pos(node.else_body, node.pos))
        else:
            self.end_frame(what, results, last_pos(node.body, node.pos))
        self.record(node.pos, 'end')
        self.frames.pop()
        self.push(results)

    def check_instr(self, instr):
        op = instr.op
        what = f"'{op}'"
        if op in SIGNATURES:
            operands, results = SIGNATURES[op]
            self.pop_operands(what, instr.pos, operands)
            self.push(results)
        elif op in ('local.get', 'local.set', 'local.tee'):
            var = self.find_var(instr)
            instr.idx = var.index
            if op == 'local.get':
                self.push([var.type])
            else:
                self.pop_operands(what, instr.pos, [var.type])
                if op == 'local.tee':
                    self.push([var.type])
        elif op == 'call':
            callee = self.find_func(instr)
            instr.idx = callee.index
            self.pop_operands(what + f' {callee.label()}', instr.pos, callee.params)
            self.push([callee.result] if callee.result else [])
        elif op == 'return':
            self.pop_operands(what, instr.pos, [self.func.result] if self.func.result else [])
            self.make_unreachable()
        elif op in ('br', 'br_if'):
            depth, frame = self.find_label(instr)
            instr.idx = depth
            if op == 'br_if':
                self.pop_operands(what, instr.pos, [I32])
            self.pop_operands(what, instr.pos, frame.label_types)
            if op == 'br_if':
                self.push(frame.label_types)
            else:
                self.make_unreachable()
        else:                                    # the parser only lets known ops through
            raise err(instr.pos, f'unsupported instruction {op}')
        self.record(instr.pos, instr_text(instr))
