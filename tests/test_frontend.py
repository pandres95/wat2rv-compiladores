"""Tests for the front end (lexer, parser, checker). Standard library only.

Run from the project folder:   python3 -m unittest discover -s tests -v
"""
import os
import unittest

from wat2rv import literals
from wat2rv.check import SIGNATURES, check
from wat2rv.dump import dump_symbols, dump_tokens, dump_tree, dump_trace
from wat2rv.errors import CompileError
from wat2rv.lexer import tokenize
from wat2rv.parser import IMMEDIATE, parse
from wat2rv.tree import Block

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def example(name):
    with open(os.path.join(ROOT, 'examples', name)) as f:
        return f.read()


def front_end(src):
    module = parse(tokenize(src))
    return module, check(module)


def error_of(src):
    try:
        front_end(src)
    except CompileError as e:
        return e
    raise AssertionError('expected a CompileError')


def wrap(body, sig='(param $a f32) (param $n i32) (result f32)'):
    return f'(module (func $f {sig}\n{body}))'


# (literal, expected binary32 bits). Every entry up to and including the NaNs
# was also run through wat2wasm (wabt 1.0.42) and gave the same 4 bytes.
F32_TABLE = [
    ('0.0', 0x00000000), ('-0.0', 0x80000000), ('1.0', 0x3F800000), ('-1.0', 0xBF800000),
    ('0.1', 0x3DCCCCCD), ('3.14159', 0x40490FD0), ('1e10', 0x501502F9), ('1e-10', 0x2EDBE6FF),
    ('1e38', 0x7E967699), ('1_000.5', 0x447A2000), ('+1.5', 0x3FC00000), ('1.5e+2', 0x43160000),
    ('1.5E2', 0x43160000), ('123456789012345678901234567890', 0x6FC77488),
    # integers around 2**24, where f32 stops being exact (ties go to even)
    ('16777216', 0x4B800000), ('16777217', 0x4B800000), ('16777218', 0x4B800001),
    ('16777219', 0x4B800002), ('33554435', 0x4C000001),
    ('8388608.5', 0x4B000000), ('8388609.5', 0x4B000002),
    # halfway cases: 1 + 2**-24 is exactly between 1.0 and the next f32
    ('1.00000005960464477539062500', 0x3F800000),     # exact tie -> even (down)
    ('1.00000005960464477539062501', 0x3F800001),     # just above the tie -> up
    ('1.00000005960464477539062499', 0x3F800000),     # just below -> down
    ('1.000000178813934326171875', 0x3F800002),       # exact tie between odd and even -> even (up)
    ('1.0000001788139343261718750001', 0x3F800002),
    ('1.0000001788139343261718749999', 0x3F800001),
    ('0x1.0000008p0', 0x3F800000), ('0x1.0000018p0', 0x3F800001),
    # largest finite f32 and the boundary to infinity
    ('340282346638528859811704183484516925440', 0x7F7FFFFF),
    ('3.4028234663852886e38', 0x7F7FFFFF), ('3.4028235677973362e38', 0x7F7FFFFF),
    ('3.4028235677973366e38', 0x7F7FFFFF), ('0x1.fffffep127', 0x7F7FFFFF),
    ('0x1.fffffe0000001p127', 0x7F7FFFFF),
    # subnormals and the smallest normal
    ('1e-45', 0x00000001), ('1.4e-45', 0x00000001), ('7e-46', 0x00000000), ('1e-46', 0x00000000),
    ('7.006492321624085354618647916449580656401309709350e-46', 0x00000000),   # exact tie -> 0
    ('7.006492321624085354618647916449580656401309709351e-46', 0x00000000),
    ('1.17549435e-38', 0x00800000), ('1.1754942e-38', 0x007FFFFF),
    ('0x1p-149', 0x00000001), ('0x1p-150', 0x00000000), ('0x1p-126', 0x00800000),
    ('0x0.fffffep-126', 0x007FFFFF),
    # hex floats
    ('0x1p0', 0x3F800000), ('0x1.8p1', 0x40400000), ('0x10', 0x41800000), ('0xA.8p0', 0x41280000),
    # infinities and NaNs
    ('inf', 0x7F800000), ('-inf', 0xFF800000), ('+inf', 0x7F800000),
    ('nan', 0x7FC00000), ('-nan', 0xFFC00000), ('nan:0x1', 0x7F800001),
    ('nan:0x7fffff', 0x7FFFFFFF), ('nan:0x200000', 0x7FA00000), ('-nan:0x1234', 0xFF801234),
]

# Not accepted by wat2wasm (it calls these literals out of range), but the
# project rounds them to the nearest value, which is infinity.
F32_OVERFLOW = [
    ('3.5e38', 0x7F800000), ('1e39', 0x7F800000), ('-1e400', 0xFF800000), ('0x1p128', 0x7F800000),
    ('0x1.ffffffp127', 0x7F800000),
    ('340282356779733661637539395458142568448', 0x7F800000),    # exactly 2**128 - 2**103: tie -> even -> inf
]

# wat2wasm gets these two hex-float subnormal roundings wrong (it returns 0 and
# 0x7FFFFF). The exact value is above the halfway point, so the right answer is
# 1 and 0x800000. Checked with an independent single rounding from exact binary64.
F32_WABT_DISAGREES = [('0x1.000002p-150', 0x00000001), ('0x0.fffffffp-126', 0x00800000)]


class LiteralTests(unittest.TestCase):
    def test_f32_table(self):
        for text, bits in F32_TABLE + F32_OVERFLOW + F32_WABT_DISAGREES:
            with self.subTest(literal=text):
                self.assertEqual(literals.f32_bits(text), bits, f'{text}: got 0x{literals.f32_bits(text):08X}')

    def test_bad_f32_literals(self):
        for text in ['.5', '0x.8p0', '1e', '1x', 'nan:0x0', 'nan:0x800000', '--1', '1__0']:
            with self.subTest(literal=text):
                with self.assertRaises(ValueError):
                    literals.f32_bits(text)

    def test_huge_exponents_do_not_hang(self):
        self.assertEqual(literals.f32_bits('1e999999999'), 0x7F800000)
        self.assertEqual(literals.f32_bits('1e-999999999'), 0)
        self.assertEqual(literals.f32_bits('0x1p99999999'), 0x7F800000)
        self.assertEqual(literals.f32_bits('-0x1p-99999999'), 0x80000000)

    def test_i32(self):
        cases = [('0', 0), ('42', 42), ('-1', 0xFFFFFFFF), ('0xFF', 255), ('-0x80000000', 0x80000000),
                 ('4294967295', 0xFFFFFFFF), ('-2147483648', 0x80000000), ('1_000', 1000)]
        for text, bits in cases:
            with self.subTest(literal=text):
                self.assertEqual(literals.i32_bits(text), bits)
        for text in ['4294967296', '-2147483649', '1.5', 'abc']:
            with self.subTest(literal=text):
                with self.assertRaises(ValueError):
                    literals.i32_bits(text)


class LexerTests(unittest.TestCase):
    def test_area_tokens(self):
        toks = tokenize(example('area.wat'))
        got = [(t.kind, t.text, t.pos.line, t.pos.col) for t in toks]
        self.assertEqual(got[:9], [
            ('LPAREN', '(', 2, 1), ('KEYWORD', 'module', 2, 2),
            ('LPAREN', '(', 3, 3), ('KEYWORD', 'func', 3, 4), ('ID', '$area', 3, 9),
            ('LPAREN', '(', 3, 15), ('KEYWORD', 'export', 3, 16), ('STRING', 'area', 3, 23),
            ('RPAREN', ')', 3, 29)])
        self.assertIn(('NUMBER', '3.14159', 7, 15), got)
        self.assertEqual(got[-1], ('EOF', '', 9, 1))
        self.assertEqual(len(got), 29)
        self.assertEqual(dump_tokens(toks).splitlines()[0], '    2:1  LPAREN   (')

    def test_comments_are_skipped(self):
        toks = tokenize('(module ;; line comment\n (; block (; nested ;) still ;) )')
        self.assertEqual([t.text for t in toks], ['(', 'module', ')', ''])
        self.assertEqual((toks[2].pos.line, toks[2].pos.col), (2, 33))

    def test_lexical_errors(self):
        for src, line, col in [('(module\n  #)', 2, 3), ('(module (; open', 1, 9),
                               ('(module "open', 1, 9), ('(module $)', 1, 9), ('(module 1.5e#)', 1, 13),
                               ('(module "a\\qb")', 1, 12)]:
            with self.subTest(src=src):
                e = error_of(src)
                self.assertEqual((e.phase, e.pos.line, e.pos.col), ('lexical', line, col))

    def test_string_escapes(self):
        toks = tokenize(r'"a\n\41\"b"')
        self.assertEqual(toks[0].text, 'a\nA"b')


class ParserTests(unittest.TestCase):
    def ops(self, body):
        """Operations of a function body, flattened, as 'op imm' strings."""
        out = []
        for n in body:
            if isinstance(n, Block):
                out.append(n.kind)
                out += self.ops(n.body)
                if n.else_body is not None:
                    out.append('else')
                    out += self.ops(n.else_body)
                out.append('end')
            else:
                out.append(n.op if n.imm is None else f'{n.op} {n.imm}')
        return out

    def test_area_tree(self):
        module = parse(example('area.wat'))
        self.assertEqual(len(module.funcs), 1)
        f = module.funcs[0]
        self.assertEqual((f.name, f.export, f.result), ('$area', 'area', 'f32'))
        self.assertEqual([(p.name, p.type) for p in f.params], [('$r', 'f32')])
        self.assertEqual(self.ops(f.body), ['local.get $r', 'local.get $r', 'f32.mul',
                                            f'f32.const {0x40490FD0}', 'f32.mul'])
        self.assertEqual((f.body[3].pos.line, f.body[3].pos.col), (7, 5))
        tree = dump_tree(module).splitlines()
        self.assertEqual(tree[0], 'Module')
        self.assertIn('f32.const 0x40490fd0 (3.14159012)', tree[-2])

    def test_folded_equals_flat(self):
        flat = parse('(module (func (param $a f32) (param $b f32) (result f32) '
                     'local.get $a local.get $b f32.add f32.const 1.5 f32.mul))')
        folded = parse('(module (func (param $a f32) (param $b f32) (result f32) '
                       '(f32.mul (f32.add (local.get $a) (local.get $b)) (f32.const 1.5))))')
        self.assertEqual(self.ops(flat.funcs[0].body), self.ops(folded.funcs[0].body))

    def test_flat_and_folded_control(self):
        flat = parse('(module (func (param $n i32) (result i32) '
                     'local.get $n if $c (result i32) i32.const 1 else i32.const 2 end $c))')
        folded = parse('(module (func (param $n i32) (result i32) '
                       '(if $c (result i32) (local.get $n) (then (i32.const 1)) (else (i32.const 2)))))')
        self.assertEqual(self.ops(flat.funcs[0].body), self.ops(folded.funcs[0].body))
        self.assertEqual(self.ops(flat.funcs[0].body),
                         ['local.get $n', 'if', 'i32.const 1', 'else', 'i32.const 2', 'end'])
        blk = parse('(module (func block $b loop $l br $b end end))')
        self.assertEqual(self.ops(blk.funcs[0].body), ['block', 'loop', 'br $b', 'end', 'end'])

    def test_params_and_locals(self):
        m = parse('(module (func $f (param i32 f32) (param $x f32) (result i32) (local i32 i32) (local $y f32)))')
        f = m.funcs[0]
        self.assertEqual([(p.name, p.type) for p in f.params], [(None, 'i32'), (None, 'f32'), ('$x', 'f32')])
        self.assertEqual([(p.name, p.type) for p in f.locals], [(None, 'i32'), (None, 'i32'), ('$y', 'f32')])

    def test_constants_are_bits(self):
        m = parse('(module (func i32.const -1 i32.const 0xFF f32.const -0.0 f32.const nan))')
        self.assertEqual([i.imm for i in m.funcs[0].body], [0xFFFFFFFF, 255, 0x80000000, 0x7FC00000])

    def test_syntax_errors(self):
        cases = [
            ('(module\n (func (param $r f32 (result f32)))', 2, 'expected \')\''),
            ('(module (func', 1, 'end of file'),
            ('(module (func local.get))', 1, 'needs a local'),
            ('(module (func f32.const))', 1, 'needs a number'),
            ('(module (func f32.const 1e))', 1, 'invalid f32'),
            ('(module (func f32.sqrt))', 1, 'unsupported instruction'),
            ('(module (func (param f64)))', 1, 'not supported'),
            ('(module (func (result f32) (result f32)))', 1, 'at most one result'),
            ('(module (func (result f32) (param f32)))', 1, 'out of order'),
            ('(module (func block))', 1, "expected 'end'"),
            ('(module (func end))', 1, 'without a matching block'),
            ('(module (func block $a end $b))', 1, 'does not match'),
            ('(module)\n(module)', 2, 'unexpected'),
            ('(module (func (if (then))) ) )', 1, 'unexpected'),
        ]
        for src, line, text in cases:
            with self.subTest(src=src):
                e = error_of(src)
                self.assertEqual(e.phase, 'syntax')
                self.assertEqual(e.pos.line, line)
                self.assertIn(text, e.message)

    def test_op_tables_agree(self):
        extra = {'local.get', 'local.set', 'local.tee', 'call', 'br', 'br_if', 'return'}
        self.assertEqual(set(IMMEDIATE), set(SIGNATURES) | extra)


class CheckerTests(unittest.TestCase):
    def test_valid_examples(self):
        for name in ['area.wat', 'horner.wat', 'average.wat', 'dist2.wat']:
            with self.subTest(example=name):
                module, symbols = front_end(example(name))
                self.assertEqual(len(symbols.funcs), len(module.funcs))

    def test_error_examples(self):
        # (file, phase, line the error must point at)
        for name, phase, line in [('err_lex.wat', 'lexical', 6), ('err_syntax.wat', 'syntax', 3),
                                  ('err_type.wat', 'type', 6), ('err_symbol.wat', 'symbol', 5)]:
            with self.subTest(example=name):
                e = error_of(example(name))
                self.assertEqual((e.phase, e.pos.line), (phase, line), e.format(name))

    def test_symbols_and_resolution(self):
        module, symbols = front_end(example('average.wat'))
        f = symbols.funcs[0]
        self.assertEqual([(v.index, v.name, v.type, v.kind) for v in f.vars],
                         [(0, '$n', 'i32', 'param'), (1, '$i', 'i32', 'local'), (2, '$sum', 'f32', 'local')])
        body = module.funcs[0].body
        self.assertEqual((body[1].op, body[1].imm, body[1].idx), ('local.set', '$i', 1))
        block = body[2]
        br_if = block.body[0].body[3]
        self.assertEqual((br_if.op, br_if.imm, br_if.idx), ('br_if', '$done', 1))
        self.assertEqual(block.body[0].body[-1].idx, 0)            # br $next
        self.assertIn('$sum', dump_symbols(symbols))
        self.assertIn('[f32 f32]', dump_trace(symbols))

    def test_call_resolution_goes_forward_too(self):
        module, symbols = front_end('(module (func $a (result f32) call $b) (func $b (result f32) f32.const 1))')
        self.assertEqual(module.funcs[0].body[0].idx, 1)
        e = error_of('(module (func call $nope))')
        self.assertEqual((e.phase, e.pos.col), ('symbol', 15))
        self.assertIn('unknown function', e.message)

    def test_numeric_names(self):
        front_end(wrap('local.get 1 local.set 1 local.get 0'))
        e = error_of(wrap('local.get 5'))
        self.assertIn('unknown local', e.message)

    def test_type_errors(self):
        cases = [
            (wrap('local.get $a local.get $n f32.add'), 'type', 'expects f32 but found i32'),
            (wrap('local.get $n f32.neg'), 'type', 'expects f32 but found i32'),
            (wrap('local.get $a f32.add'), 'type', 'stack underflow'),
            (wrap('f32.neg'), 'type', 'stack underflow'),
            (wrap('local.get $n'), 'type', 'should leave f32'),
            (wrap('local.get $a local.get $a'), 'type', 'extra value'),
            (wrap(''), 'type', 'should leave f32'),
            (wrap('local.get $a local.set $n local.get $a'), 'type', 'expects i32 but found f32'),
            (wrap('local.get $a f32.const 1 f32.lt'), 'type', 'should leave f32 on the stack but found i32'),
            (wrap('f32.const 1 if end local.get $a'), 'type', "expects i32 but found f32"),
            (wrap('local.get $n if (result f32) f32.const 1 end'), 'type', 'needs an \'else\''),
            (wrap('block (result f32) i32.const 1 end'), 'type', 'should leave f32'),
            (wrap('local.get $a br_if 0'), 'type', "expects i32 but found f32"),
            (wrap('local.get $a local.get $a call $f'), 'type', 'expects i32 but found f32'),
        ]
        for src, phase, text in cases:
            with self.subTest(src=src):
                e = error_of(src)
                self.assertEqual(e.phase, phase)
                self.assertIn(text, e.message)

    def test_symbol_errors(self):
        cases = [
            (wrap('local.get $zzz'), 'undeclared local $zzz'),
            (wrap('br $nowhere'), 'unknown label $nowhere'),
            (wrap('br 3'), 'bad label'),
            ('(module (func $f) (func $f))', 'duplicate function'),
            ('(module (func (param $x i32) (local $x i32)))', 'duplicate name $x'),
            ('(module (func (export "a")) (func (export "a")))', 'duplicate export'),
        ]
        for src, text in cases:
            with self.subTest(src=src):
                e = error_of(src)
                self.assertEqual(e.phase, 'symbol')
                self.assertIn(text, e.message)

    def test_labels(self):
        # br to the function itself returns; a label is not visible outside its block
        front_end(wrap('local.get $a br 0'))
        e = error_of(wrap('block $b end br $b local.get $a'))
        self.assertIn('unknown label $b', e.message)
        # inside a loop, br carries nothing; inside a block with a result, it carries one value
        front_end(wrap('loop $l br $l end local.get $a'))
        front_end(wrap('block $b (result f32) f32.const 1 br $b end'))
        e = error_of(wrap('block $b (result f32) br $b end'))
        self.assertEqual(e.phase, 'type')

    def test_unreachable_code_is_polymorphic(self):
        front_end(wrap('local.get $a br 0 f32.add'))                  # after br, the stack can supply anything
        front_end(wrap('local.get $a return f32.add'))
        e = error_of(wrap('local.get $a br 0 f32.const 1 f32.const 2'))           # but what is pushed must still balance
        self.assertIn('extra value', e.message)

    def test_if_else_checks_both_branches(self):
        front_end(wrap('local.get $n if (result f32) f32.const 1 else local.get $a end'))
        e = error_of(wrap('local.get $n if (result f32) f32.const 1 else local.get $n end'))
        self.assertIn('else branch', e.message)

    def test_error_text_has_position(self):
        e = error_of(example('err_lex.wat'))
        self.assertEqual(e.format('x.wat'), "x.wat:6:13: lexical error: invalid character '@'")


if __name__ == '__main__':
    unittest.main()
