"""Number literals: text -> exact bits.

f32 literals are converted with exact arithmetic (fractions.Fraction) and
rounded ONCE to the nearest binary32 value, ties to even. Going through a
Python float first would round twice (decimal -> binary64 -> binary32) and
can give a wrong last bit.

Every function raises ValueError(message) on a bad literal; the parser turns
that into a CompileError with a position.
"""
import re
from fractions import Fraction

F32_INF = 0x7F800000
F32_QNAN = 0x7FC00000        # canonical quiet NaN written by plain 'nan'
SIGN = 0x80000000

_UNDERSCORE = re.compile(r'(?<=[0-9a-fA-F])_(?=[0-9a-fA-F])')
_DEC_INT = re.compile(r'^([+-]?)(\d+)$')
_HEX_INT = re.compile(r'^([+-]?)0x([0-9a-fA-F]+)$')
_DEC_FLOAT = re.compile(r'^(\d+)(?:\.(\d*))?(?:[eE]([+-]?\d+))?$')
_HEX_FLOAT = re.compile(r'^0x([0-9a-fA-F]+)(?:\.([0-9a-fA-F]*))?(?:[pP]([+-]?\d+))?$')


def _clean(text):
    """Drop the '_' that WAT allows between digits (1_000)."""
    return _UNDERSCORE.sub('', text)


def parse_int(text):
    """Integer literal (decimal or 0x hex, optional sign) -> Python int."""
    t = _clean(text)
    m = _DEC_INT.match(t)
    if m:
        value = int(m.group(2))
    else:
        m = _HEX_INT.match(t)
        if not m:
            raise ValueError(f'invalid integer literal {text!r}')
        value = int(m.group(2), 16)
    return -value if m.group(1) == '-' else value


def parse_uint(text):
    """Unsigned index (local, function or label number)."""
    if text[:1] in '+-':
        raise ValueError(f'expected an unsigned index, found {text!r}')
    return parse_int(text)


def i32_bits(text):
    """i32.const literal -> 32-bit pattern (0..2**32-1). -1 gives 0xFFFFFFFF."""
    value = parse_int(text)
    if not -2**31 <= value < 2**32:
        raise ValueError(f'i32 constant out of range: {text}')
    return value & 0xFFFFFFFF


def f32_bits(text):
    """f32.const literal -> IEEE 754 binary32 bit pattern (int)."""
    t = _clean(text)
    sign = 0
    if t[:1] in '+-':
        sign = SIGN if t[0] == '-' else 0
        t = t[1:]
    # special values
    if t == 'inf':
        return sign | F32_INF
    if t == 'nan':
        return sign | F32_QNAN
    if t.startswith('nan:0x'):
        try:
            payload = int(t[6:], 16)
        except ValueError:
            raise ValueError(f'invalid NaN payload in {text!r}')
        if not 1 <= payload < 2**23:
            raise ValueError(f'NaN payload out of range in {text!r}')
        return sign | F32_INF | payload
    # finite values: build the exact value as value = mant * base**exp
    m = _HEX_FLOAT.match(t)
    if m:
        frac = m.group(2) or ''
        mant = int(m.group(1) + frac, 16)
        exp2 = int(m.group(3) or 0) - 4 * len(frac)
        mag = mant.bit_length() + exp2          # value < 2**mag
        if mant == 0 or mag < -400:
            return sign
        if mag > 200:
            return sign | F32_INF
        value = Fraction(mant) * Fraction(2) ** exp2
    else:
        m = _DEC_FLOAT.match(t)
        if not m:
            raise ValueError(f'invalid f32 literal {text!r}')
        frac = m.group(2) or ''
        mant = int(m.group(1) + frac)
        exp10 = int(m.group(3) or 0) - len(frac)
        digits = len(str(mant))                  # 10**(digits-1+exp10) <= value < 10**(digits+exp10)
        if mant == 0 or digits + exp10 < -50:
            return sign
        if digits - 1 + exp10 > 40:
            return sign | F32_INF
        value = Fraction(mant) * Fraction(10) ** exp10
    return sign | _round_to_f32(value)


def _round_to_f32(value):
    """Exact positive Fraction -> binary32 bits, nearest, ties to even."""
    n, d = value.numerator, value.denominator
    # e = floor(log2(value)), found exactly with integer comparisons
    e = n.bit_length() - d.bit_length()
    if (n >= d << e) if e >= 0 else (n << -e >= d):
        pass
    else:
        e -= 1
    # spacing between neighbouring f32 values around this magnitude
    if e < -126:
        quantum_exp = -149           # subnormal range: fixed spacing
    else:
        quantum_exp = e - 23         # normal range: 24 significant bits
    q = value / Fraction(2) ** quantum_exp      # value measured in quanta
    whole = q.numerator // q.denominator
    rest = q - whole
    if rest > Fraction(1, 2) or (rest == Fraction(1, 2) and whole % 2 == 1):
        whole += 1
    if e < -126:
        return whole                 # 0..2**23; 2**23 is exactly the smallest normal
    if whole == 2**24:               # rounded up to the next power of two
        whole //= 2
        e += 1
    if e > 127:
        return F32_INF
    return ((e + 127) << 23) | (whole - 2**23)
