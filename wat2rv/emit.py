"""Phase 6: three-address IR -> RV32IM GNU assembly (integer instructions only).

Naive storage: every local and every temporary lives in its own 4-byte slot
of the stack frame, addressed from sp. Before each operation we load the
operands into registers, and after it we store the result back to its slot.
No register is kept across IR instructions, so calls (which destroy a0-a7 and
t0-t6) are never a problem. Only ra is saved, since we call other functions.

Frame layout (offsets from sp), low to high:
    [ locals: params then declared locals ][ temporaries ][ saved ra ] padding

Calling convention ilp32 without float registers: an f32 is just 32 bits in
an integer register. Arguments go in a0, a1, ...; the result comes back in a0.
"""
from .lower import BackendError

MAX_ARGS = 8                # a0..a7
IMM_MIN, IMM_MAX = -2048, 2047


def fits(n):
    return IMM_MIN <= n <= IMM_MAX


class FuncEmitter:
    def __init__(self, f):
        self.f = f
        self.lines = []
        self.nlocals = f.nlocals
        self.ra_offset = 4 * (f.nlocals + f.ntemps)
        self.frame = (self.ra_offset + 4 + 15) & ~15      # keep sp 16-aligned

    # -- text helpers
    def out(self, text):
        self.lines.append('    ' + text)

    def label_name(self, name):
        return f'.L{self.f.symbol}_{name}'

    def local_off(self, index):
        return 4 * index

    def temp_off(self, t):
        return 4 * (self.nlocals + t)

    def load(self, reg, off):
        if fits(off):
            self.out(f'lw {reg}, {off}(sp)')
        else:                                   # offset too big for 12 bits
            self.out(f'li t2, {off}')
            self.out('add t2, sp, t2')
            self.out(f'lw {reg}, 0(t2)')

    def store(self, reg, off):
        if fits(off):
            self.out(f'sw {reg}, {off}(sp)')
        else:
            self.out(f'li t2, {off}')
            self.out('add t2, sp, t2')
            self.out(f'sw {reg}, 0(t2)')

    def load_temp(self, reg, t):
        self.load(reg, self.temp_off(t))

    def store_temp(self, reg, t):
        self.store(reg, self.temp_off(t))

    # -- the function
    def emit(self):
        f = self.f
        if f.nparams > MAX_ARGS:
            raise BackendError(f'function {f.symbol}: more than {MAX_ARGS} '
                               'parameters are not supported')
        sym = f.symbol
        self.lines.append('    .text')
        self.lines.append('    .align 2')
        if f.export:
            self.lines.append(f'    .globl {sym}')
        self.lines.append(f'    .type {sym}, @function')
        self.lines.append(f'{sym}:')
        self.prologue()
        for i, node in enumerate(f.code):
            last = i == len(f.code) - 1
            self.node(node, last)
        self.lines.append(f'{self.label_name("ret")}:')
        self.epilogue()
        self.lines.append(f'    .size {sym}, .-{sym}')
        self.lines.append('')
        return self.lines

    def prologue(self):
        if fits(-self.frame):
            self.out(f'addi sp, sp, -{self.frame}')
        else:
            self.out(f'li t0, {self.frame}')
            self.out('sub sp, sp, t0')
        self.store('ra', self.ra_offset)
        for i in range(self.f.nparams):             # arguments -> local slots
            self.store(f'a{i}', self.local_off(i))
        for i in range(self.f.nparams, self.nlocals):   # wasm zeroes locals
            self.store('zero', self.local_off(i))

    def epilogue(self):
        self.load('ra', self.ra_offset)
        if fits(self.frame):
            self.out(f'addi sp, sp, {self.frame}')
        else:
            self.out(f'li t0, {self.frame}')
            self.out('add sp, sp, t0')
        self.out('ret')

    # -- IR nodes
    def node(self, n, last):
        kind = type(n).__name__
        if kind != 'Label':
            self.lines.append(f'    # {n}')       # show the IR line as a comment
        getattr(self, 'do_' + kind)(n, last)

    def do_Const(self, n, last):
        self.out(f'li t0, 0x{n.value:08x}')
        self.store_temp('t0', n.dst)

    def do_GetLocal(self, n, last):
        self.load('t0', self.local_off(n.index))
        self.store_temp('t0', n.dst)

    def do_SetLocal(self, n, last):
        self.load_temp('t0', n.src)
        self.store('t0', self.local_off(n.index))

    def do_Move(self, n, last):
        self.load_temp('t0', n.src)
        self.store_temp('t0', n.dst)

    def do_Unary(self, n, last):
        mask, op = ('0x80000000', 'xor') if n.op == 'neg' else ('0x7fffffff', 'and')
        self.load_temp('t0', n.src)
        self.out(f'li t1, {mask}')
        self.out(f'{op} t0, t0, t1')
        self.store_temp('t0', n.dst)

    def do_Binary(self, n, last):
        self.load_temp('t0', n.a)
        self.load_temp('t1', n.b)
        steps = {
            'add': ['add t0, t0, t1'],
            'sub': ['sub t0, t0, t1'],
            'mul': ['mul t0, t0, t1'],
            'lt_s': ['slt t0, t0, t1'],
            'gt_s': ['slt t0, t1, t0'],
            'le_s': ['slt t0, t1, t0', 'xori t0, t0, 1'],
            'ge_s': ['slt t0, t0, t1', 'xori t0, t0, 1'],
            'eq': ['xor t0, t0, t1', 'seqz t0, t0'],
            'ne': ['xor t0, t0, t1', 'snez t0, t0'],
        }[n.op]
        for s in steps:
            self.out(s)
        self.store_temp('t0', n.dst)

    def do_CmpZero(self, n, last):
        self.load_temp('t0', n.src)
        steps = {
            'eq': ['seqz t0, t0'],
            'ne': ['snez t0, t0'],
            'lt': ['sltz t0, t0'],
            'gt': ['sgtz t0, t0'],
            'le': ['sgtz t0, t0', 'xori t0, t0, 1'],
            'ge': ['sltz t0, t0', 'xori t0, t0, 1'],
        }[n.cond]
        for s in steps:
            self.out(s)
        self.store_temp('t0', n.dst)

    def do_Call(self, n, last):
        if len(n.args) > MAX_ARGS:
            raise BackendError(f'call to {n.target}: more than {MAX_ARGS} '
                               'arguments are not supported')
        for i, t in enumerate(n.args):
            self.load_temp(f'a{i}', t)
        self.out(f'call {n.target}')
        if n.dst is not None:
            self.store_temp('a0', n.dst)

    def do_Label(self, n, last):
        self.lines.append(f'{self.label_name(n.name)}:')

    def do_Jump(self, n, last):
        self.out(f'j {self.label_name(n.target)}')

    def do_Branch(self, n, last):
        self.load_temp('t0', n.cond)
        word = 'beqz' if n.if_zero else 'bnez'
        self.out(f'{word} t0, {self.label_name(n.target)}')

    def do_Return(self, n, last):
        if n.src is not None:
            self.load_temp('a0', n.src)
        if not last:                    # the epilogue follows right after
            self.out(f'j {self.label_name("ret")}')


def emit_exports(irmod):
    """A table so the C test program can find each export by name."""
    exported = [f for f in irmod.funcs if f.export]
    lines = ['    .section .rodata', '    .align 2']
    for i, f in enumerate(exported):
        lines.append(f'.Lexport_name{i}:')
        lines.append(f'    .asciz "{f.export}"')
    lines.append('    .align 2')
    lines.append('    .globl wat_export_count')
    lines.append('wat_export_count:')
    lines.append(f'    .word {len(exported)}')
    lines.append('    .globl wat_exports')
    lines.append('wat_exports:                 # name, function, nparams, has_result')
    for i, f in enumerate(exported):
        lines.append(f'    .word .Lexport_name{i}, {f.symbol}, '
                     f'{f.nparams}, {1 if f.result else 0}')
    lines.append('    .word 0, 0, 0, 0             # end marker')
    lines.append('')
    return lines


def emit_module(irmod):
    lines = ['# generated by wat2rv: RV32IM, integer instructions only', '']
    for f in irmod.funcs:
        lines.extend(FuncEmitter(f).emit())
    lines.extend(emit_exports(irmod))
    return '\n'.join(lines)
