"""Hand-built syntax trees for the back-end tests (no parser needed).

Each case is a tree.Module using integer immediates (local indices, function
indices, branch depths), plus a Python reference for the expected bits.
"""
import math
import struct
from dataclasses import dataclass
from typing import Callable, Optional

from wat2rv import tree

POS = tree.Pos(0, 0)


# ------------------------------------------------ bit helpers and reference
def f2b(x):
    """Round a Python float once to f32 and return its 32 bits."""
    try:
        return struct.unpack('<I', struct.pack('<f', x))[0]
    except OverflowError:
        return 0x7F800000 if x > 0 else 0xFF800000


def b2f(bits):
    return struct.unpack('<f', struct.pack('<I', bits))[0]


def is_nan_bits(bits):
    return (bits & 0x7F800000) == 0x7F800000 and (bits & 0x007FFFFF) != 0


def r_add(a, b): return f2b(b2f(a) + b2f(b))
def r_sub(a, b): return f2b(b2f(a) - b2f(b))
def r_mul(a, b): return f2b(b2f(a) * b2f(b))


def r_div(a, b):
    x, y = b2f(a), b2f(b)
    if y == 0:
        if x == 0 or math.isnan(x):
            return 0x7FC00000
        sign = math.copysign(1.0, x) * math.copysign(1.0, y)
        return 0x7F800000 if sign > 0 else 0xFF800000
    return f2b(x / y)


# ----------------------------------------------------------- tree builders
def I(op, imm=None):
    return tree.Instr(op, imm, POS)


def block(kind, body, result=None, else_body=None, label=None):
    return tree.Block(kind, label, result, body, else_body, POS)


def func(export, params, result, body, locals_=(), name=None):
    return tree.Func(
        name, export, [tree.Param(None, t, POS) for t in params], result,
        [tree.Param(None, t, POS) for t in locals_], body, POS)


def fconst(x):
    return I('f32.const', f2b(x))


@dataclass
class Case:
    name: str
    module: tree.Module
    export: str
    params: list                # 'f32' or 'i32' per parameter
    ref: Callable               # ref(*arg_bits) -> expected bits
    wat: Optional[str] = None   # examples/ file doing the same, if any
    quick_inputs: Optional[list] = None   # override the default input grid


def build_cases():
    cases = []

    # area(r) = r * r * 3.14159
    area = func('area', ['f32'], 'f32', [
        I('local.get', 0), I('local.get', 0), I('f32.mul'),
        fconst(3.14159), I('f32.mul')])
    cases.append(Case('area', tree.Module([area]), 'area', ['f32'],
                      lambda r: r_mul(r_mul(r, r), f2b(3.14159)), 'area.wat'))

    # repeat_add(x, n): add x to an accumulator n times (loop + br_if)
    #   block { loop { br_if 1 (n < 1); acc += x; n -= 1; br 0 } } acc
    loop_body = [
        I('local.get', 1), I('i32.const', 1), I('i32.lt_s'), I('br_if', 1),
        I('local.get', 2), I('local.get', 0), I('f32.add'), I('local.set', 2),
        I('local.get', 1), I('i32.const', 1), I('i32.sub'), I('local.set', 1),
        I('br', 0)]
    rep = func('repeat_add', ['f32', 'i32'], 'f32', [
        block('block', [block('loop', loop_body)]),
        I('local.get', 2)], locals_=['f32'])

    def ref_rep(x, n):
        acc = 0
        for _ in range(n):
            acc = r_add(acc, x)
        return acc
    cases.append(Case('repeat_add', tree.Module([rep]), 'repeat_add',
                      ['f32', 'i32'], ref_rep))

    # horner(x) = ((2x - 6) x + 2) x - 1
    h = [fconst(2.0), I('local.get', 0), I('f32.mul'), fconst(6.0), I('f32.sub'),
         I('local.get', 0), I('f32.mul'), fconst(2.0), I('f32.add'),
         I('local.get', 0), I('f32.mul'), fconst(1.0), I('f32.sub')]

    def ref_horner(x):
        p = r_sub(r_mul(f2b(2.0), x), f2b(6.0))
        p = r_add(r_mul(p, x), f2b(2.0))
        return r_sub(r_mul(p, x), f2b(1.0))
    cases.append(Case('horner', tree.Module([func('horner', ['f32'], 'f32', h)]),
                      'horner', ['f32'], ref_horner, 'horner.wat'))

    # average(n): sum 1.5 for i = 1..n, then divide by 4.0 (loop + br_if)
    avg_loop = [
        I('local.get', 0), I('local.get', 1), I('i32.lt_s'), I('br_if', 1),
        I('local.get', 2), fconst(1.5), I('f32.add'), I('local.set', 2),
        I('local.get', 1), I('i32.const', 1), I('i32.add'), I('local.set', 1),
        I('br', 0)]
    avg = func('average', ['i32'], 'f32', [
        I('i32.const', 1), I('local.set', 1),
        block('block', [block('loop', avg_loop)]),
        I('local.get', 2), fconst(4.0), I('f32.div')], locals_=['i32', 'f32'])

    def ref_avg(n):
        total = 0
        for _ in range(n):
            total = r_add(total, f2b(1.5))
        return r_div(total, f2b(4.0))
    cases.append(Case('average', tree.Module([avg]), 'average', ['i32'],
                      ref_avg, 'average.wat'))

    # dist2(x1, y1, x2, y2) = (x1-x2)^2 + (y1-y2)^2, with a helper function
    sq = func(None, ['f32'], 'f32',
              [I('local.get', 0), I('local.get', 0), I('f32.mul')], name='$sq')
    d = func('dist2', ['f32'] * 4, 'f32', [
        I('local.get', 0), I('local.get', 2), I('f32.sub'), I('call', 0),
        I('local.get', 1), I('local.get', 3), I('f32.sub'), I('call', 0),
        I('f32.add')])
    cases.append(Case(
        'dist2', tree.Module([sq, d]), 'dist2', ['f32'] * 4,
        lambda a, b, c, e: r_add(r_mul(r_sub(a, c), r_sub(a, c)),
                                 r_mul(r_sub(b, e), r_sub(b, e))),
        'dist2.wat', quick_inputs=[
            (0x3F800000, 0x40000000, 0x40400000, 0x40800000),
            (0x7F7FFFFF, 0, 0xFF7FFFFF, 0),
            (0x7FC00000, 0, 0, 0),
            (1, 2, 3, 4),
        ]))

    # max(a, b) = if (a > b) a else b      (if with a result)
    mx = func('fmax', ['f32', 'f32'], 'f32', [
        I('local.get', 0), I('local.get', 1), I('f32.gt'),
        block('if', [I('local.get', 0)], 'f32', [I('local.get', 1)])])
    cases.append(Case('fmax', tree.Module([mx]), 'fmax', ['f32', 'f32'],
                      lambda a, b: a if b2f(a) > b2f(b) else b))

    # nonneg(x): block (result f32) { 0.0; br_if 0 when x < 0; drop; x }
    nn = func('nonneg', ['f32'], 'f32', [block('block', [
        fconst(0.0), I('local.get', 0), fconst(0.0), I('f32.lt'),
        I('br_if', 0), I('drop'), I('local.get', 0)], 'f32')])
    cases.append(Case('nonneg', tree.Module([nn]), 'nonneg', ['f32'],
                      lambda x: 0 if b2f(x) < 0 else x))

    # early return: sign_or_zero(x) = if (x == 0) return 0.0; x
    er = func('early', ['f32'], 'f32', [
        I('local.get', 0), fconst(0.0), I('f32.eq'),
        block('if', [fconst(0.0), I('return')]),
        I('local.get', 0)])
    cases.append(Case('early', tree.Module([er]), 'early', ['f32'],
                      lambda x: 0 if b2f(x) == 0 else x))

    # one function per f32 operation, exported as its name
    binary = {'add': r_add, 'sub': r_sub, 'mul': r_mul, 'div': r_div}
    for op, ref in binary.items():
        f = func(op, ['f32', 'f32'], 'f32',
                 [I('local.get', 0), I('local.get', 1), I('f32.' + op)])
        cases.append(Case(op, tree.Module([f]), op, ['f32', 'f32'], ref))
    for op, ref in {'neg': lambda x: x ^ 0x80000000,
                    'abs': lambda x: x & 0x7FFFFFFF}.items():
        f = func(op, ['f32'], 'f32', [I('local.get', 0), I('f32.' + op)])
        cases.append(Case(op, tree.Module([f]), op, ['f32'], ref))
    compare = {
        'eq': lambda x, y: x == y, 'ne': lambda x, y: x != y,
        'lt': lambda x, y: x < y, 'le': lambda x, y: x <= y,
        'gt': lambda x, y: x > y, 'ge': lambda x, y: x >= y}
    for op, test in compare.items():
        f = func(op, ['f32', 'f32'], 'i32',
                 [I('local.get', 0), I('local.get', 1), I('f32.' + op)])
        cases.append(Case(
            'cmp_' + op, tree.Module([f]), op, ['f32', 'f32'],
            lambda a, b, test=test: int(test(b2f(a), b2f(b)))))
    return cases
