#!/usr/bin/env python3
"""Rust folding acceptance tests, run inside the course toolchain image.

    cargo build
    python3 tests/folding.py --compiler target/debug/wat2rv

Only this script and its generated artifacts use Python; all WAT compilation is
performed by the Rust executable. Artifacts go to a fresh temporary directory,
never to build/. Pass --output-dir to retain them at a chosen location.

The three checks are independent: exact bits with/without folding, fixed golden
bit patterns, and direct target libgcc calls. Python float arithmetic is not an
oracle. Arithmetic NaNs use 0x7fc00000 as observed in the initial RV32IM libgcc
baseline, including 69 NaN cases; this is not a universal WebAssembly rule.
Sign operations must preserve payloads, including signaling NaNs.

Primary sources:
https://webassembly.github.io/spec/core/exec/numerics.html
https://gcc.gnu.org/onlinedocs/gccint/Soft-float-library-routines.html
https://doc.rust-lang.org/std/primitive.f32.html
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
ROUTINES = {
    'add': '__addsf3', 'sub': '__subsf3', 'mul': '__mulsf3', 'div': '__divsf3',
    'eq': '__eqsf2', 'ne': '__nesf2', 'lt': '__ltsf2', 'le': '__lesf2',
    'gt': '__gtsf2', 'ge': '__gesf2',
}
CONDITIONS = {'eq': '==', 'ne': '!=', 'lt': '<', 'le': '<=', 'gt': '>', 'ge': '>='}


@dataclass
class Case:
    name: str
    body: str
    expected: int
    off_calls: tuple = ()
    on_calls: tuple = ()
    params: tuple = ()
    inputs: tuple = ((),)
    result: str = 'f32'
    direct: tuple = ()  # (op, a_bits, b_bits), passed to actual target libgcc
    off_sign_ops: int = 0
    locals: str = ''


def literal(bits):
    """Encode a raw pattern as exact WAT hex text without Python floats."""
    sign = '-' if bits & 0x80000000 else ''
    exponent, fraction = (bits >> 23) & 255, bits & 0x7fffff
    if exponent == 255:
        return sign + (f'nan:0x{fraction:x}' if fraction else 'inf')
    if exponent == 0:
        return sign + f'0x{fraction:x}p-149'
    return sign + f'0x{(1 << 23) | fraction:x}p{exponent - 150}'


def build_cases():
    cases = []

    def binary(name, op, a, b, expected):
        expr = f'(f32.{op} (f32.const {literal(a)}) (f32.const {literal(b)}))'
        cases.append(Case(name, expr, expected, (ROUTINES[op],),
                          result='i32' if op in CONDITIONS else 'f32', direct=(op, a, b)))

    # Fixed answers, not produced by the folding implementation or cases.py.
    for name, op, a, b, expected in [
        ('mul_exact', 'mul', 0x3fc00000, 0x40100000, 0x40580000),
        ('add_exact', 'add', 0x3fc00000, 0x40100000, 0x40700000),
        ('sub_exact', 'sub', 0x40100000, 0x3fc00000, 0x3f400000),
        ('div_exact', 'div', 0x40c00000, 0x40000000, 0x40400000),
        ('tie_even_down', 'add', 0x3f800000, 0x33800000, 0x3f800000),
        ('tie_even_up', 'add', 0x3f800001, 0x33800000, 0x3f800002),
        ('cancel', 'sub', 0x3f800000, 0x3f800000, 0),
        ('add_negative_zeros', 'add', 0x80000000, 0x80000000, 0x80000000),
        ('add_opposite_zeros', 'add', 0x80000000, 0, 0),
        ('sub_negative_zero', 'sub', 0x80000000, 0, 0x80000000),
        ('mul_negative_zero', 'mul', 0x80000000, 0x40000000, 0x80000000),
        ('div_negative_zero', 'div', 0, 0xc0000000, 0x80000000),
        ('overflow_positive', 'mul', 0x7f7fffff, 0x40000000, 0x7f800000),
        ('overflow_negative', 'mul', 0xff7fffff, 0x40000000, 0xff800000),
        ('underflow_half', 'mul', 1, 0x3f000000, 0),
        ('underflow_negative_half', 'mul', 0x80000001, 0x3f000000, 0x80000000),
        ('underflow_above_half', 'mul', 1, 0x3f000001, 1),
        ('subnormal_add', 'add', 1, 1, 2),
        ('subnormal_to_normal', 'add', 0x007fffff, 1, 0x00800000),
        ('one_third', 'div', 0x3f800000, 0x40400000, 0x3eaaaaab),
        ('div_positive_zero', 'div', 0x3f800000, 0, 0x7f800000),
        ('div_negative_divisor_zero', 'div', 0x3f800000, 0x80000000, 0xff800000),
        ('div_infinity_zero', 'div', 0xff800000, 0x80000000, 0x7f800000),
        ('zero_div_zero', 'div', 0, 0, 0x7fc00000),
        ('inf_div_inf', 'div', 0x7f800000, 0x7f800000, 0x7fc00000),
        ('inf_minus_inf', 'sub', 0x7f800000, 0x7f800000, 0x7fc00000),
        ('inf_plus_negative_inf', 'add', 0x7f800000, 0xff800000, 0x7fc00000),
        ('zero_times_inf', 'mul', 0, 0x7f800000, 0x7fc00000),
    ]:
        binary(name, op, a, b, expected)

    nans = [0x7fc00000, 0xffc00000, 0x7fc12345, 0xffc12345, 0x7f800001, 0xff800001]
    for op in ('add', 'sub', 'mul', 'div'):
        for nan in nans:
            binary(f'{op}_nan_{nan:08x}_left', op, nan, 0x3f800000, 0x7fc00000)
            binary(f'{op}_nan_{nan:08x}_right', op, 0x3f800000, nan, 0x7fc00000)
        for a, b in [(0x7fc12345, 0xffc00000), (0xffc00000, 0x7fc12345),
                     (0x7f800001, 0xffc12345), (0xffc12345, 0x7f800001)]:
            binary(f'{op}_nans_{a:08x}_{b:08x}', op, a, b, 0x7fc00000)

    for op in CONDITIONS:
        for nan in nans:
            binary(f'cmp_{op}_{nan:08x}_left', op, nan, 0x3f800000, int(op == 'ne'))
            binary(f'cmp_{op}_{nan:08x}_right', op, 0x3f800000, nan, int(op == 'ne'))
        binary(f'cmp_{op}_zeros', op, 0, 0x80000000, int(op in ('eq', 'le', 'ge')))
        binary(f'cmp_{op}_ordered', op, 0xbf800000, 0x3f800000, int(op in ('ne', 'lt', 'le')))

    for op in ('neg', 'abs'):
        for bits in [0, 0x80000000, 1, 0x80000001, 0x7f800000, 0xff800000, *nans]:
            expected = bits ^ 0x80000000 if op == 'neg' else bits & 0x7fffffff
            cases.append(Case(f'{op}_{bits:08x}',
                f'(f32.{op} (f32.const {literal(bits)}))', expected, off_sign_ops=1))

    cases.extend([
        Case('round_each_step', '(f32.sub (f32.add (f32.const 16777216) (f32.const 1)) (f32.const 16777216))',
             0, ('__addsf3', '__subsf3')),
        Case('nested', '(f32.add (f32.mul (f32.const 1.5) (f32.const 2.25)) (f32.const 0.5))',
             0x40780000, ('__mulsf3', '__addsf3')),
        Case('third_times_three', '(f32.mul (f32.div (f32.const 1) (f32.const 3)) (f32.const 3))',
             0x3f800000, ('__divsf3', '__mulsf3')),
        Case('partial', '(f32.add (local.get 0) (f32.mul (f32.const 1.5) (f32.const 2.25)))',
             0x40ac0000, ('__mulsf3', '__addsf3'), ('__addsf3',), ('f32',), ((0x40000000,),)),
        # x+0 is deliberately dynamic: replacing it with x would break -0/NaN.
        Case('dynamic_zero', '(f32.add (local.get 0) (f32.const 0))',
             0, ('__addsf3',), ('__addsf3',), ('f32',), ((0x80000000,),)),
        Case('block_constant', 'block (result f32) f32.const 1.5 f32.const 2.25 f32.mul end',
             0x40580000, ('__mulsf3',)),
        Case('block_barrier', 'f32.const 1 block (result f32) f32.const 2 end f32.add',
             0x40400000, ('__addsf3',), ('__addsf3',)),
    ])
    branch = ('local.get 0 if (result f32) f32.const 1.5 f32.const 2.25 f32.mul '
              'else f32.const 2.25 f32.const 1.5 f32.sub end')
    for flag, expected in [(0, 0x3f400000), (1, 0x40580000)]:
        cases.append(Case(f'if_arm_{flag}', branch, expected, ('__mulsf3', '__subsf3'),
                          params=('i32',), inputs=((flag,),)))
    loop = ('block loop local.get 0 i32.eqz br_if 1 '
            'local.get 1 f32.const 1.5 f32.const 2.25 f32.mul f32.add local.set 1 '
            'local.get 0 i32.const 1 i32.sub local.set 0 br 0 end end local.get 1')
    for n, expected in [(0, 0), (1, 0x40580000), (3, 0x41220000)]:
        cases.append(Case(f'loop_{n}', loop, expected, ('__mulsf3', '__addsf3'), ('__addsf3',),
                          ('i32',), ((n,),), locals='(local f32)'))
    return cases


class Runner:
    def __init__(self, output, pk):
        self.output = output
        self.pk = pk
        self.commands = []

    def run(self, command, check=True):
        command = [str(item) for item in command]
        p = subprocess.run(command, capture_output=True, text=True, timeout=60)
        self.commands.append(dict(command=command, exit_code=p.returncode,
                                  stdout=p.stdout, stderr=p.stderr))
        if check and p.returncode:
            raise RuntimeError(f'command exited {p.returncode}: {command}\n{p.stdout}{p.stderr}')
        return p

    def build(self, name, source):
        elf = self.output / (name + '.elf')
        self.run(['riscv-none-elf-gcc', '-march=rv32im', '-mabi=ilp32', '-O2',
                  source, ROOT / 'runtime/main.c', '-o', elf])
        dis = self.run(['riscv-none-elf-objdump', '-d', elf]).stdout
        (self.output / (name + '.dis')).write_text(dis)
        self.check_integer_isa(dis)
        return elf

    @staticmethod
    def check_integer_isa(disassembly):
        for line in disassembly.splitlines():
            m = re.match(r'^\s*[0-9a-f]+:\s+(?:[0-9a-f]{2,16}\s+)+([a-z][a-z0-9_.]*)', line)
            if m and ((m[1].startswith('f') and not m[1].startswith('fence')) or m[1].startswith('c.f')):
                raise RuntimeError(f'floating-point instruction found: {line}')

    def spike(self, elf, export, inputs):
        p = self.run(['spike', '--isa=rv32im_zicsr_zicntr', self.pk, elf, export,
                      *[f'{bits:x}' for bits in inputs]])
        m = re.search(r'result=0x([0-9a-f]+)\s+instret=(\d+)', p.stdout)
        if not m:
            raise RuntimeError(f'unexpected Spike output: {p.stdout} {p.stderr}')
        return int(m[1], 16), int(m[2])

    def direct_libgcc(self, cases):
        selected = [case for case in cases if case.direct]
        if not selected:
            return {}
        source = ['#include <stdint.h>', '#include <stdio.h>', '#include <string.h>']
        for op, routine in ROUTINES.items():
            ret = 'int' if op in CONDITIONS else 'float'
            source.extend([f'extern {ret} {routine}(float,float);',
                f'static {ret} (*volatile p_{op})(float,float) = {routine};'])
        source.extend(['int main(void) {', 'uint32_t a,b,r; float x,y,z; int raw;'])
        for case in selected:
            op, a, b = case.direct
            source.extend([f'a=0x{a:08x}u; b=0x{b:08x}u;',
                           'memcpy(&x,&a,4); memcpy(&y,&b,4);'])
            if op in CONDITIONS:
                source.extend([f'raw=p_{op}(x,y);', f'r=(raw {CONDITIONS[op]} 0);'])
            else:
                source.extend([f'z=p_{op}(x,y);', 'memcpy(&r,&z,4);'])
            source.append(f'printf("{case.name} %08x\\n", (unsigned)r);')
        source.extend(['return 0;', '}'])
        path, elf = self.output / 'direct-libgcc.c', self.output / 'direct-libgcc.elf'
        path.write_text('\n'.join(source) + '\n')
        self.run(['riscv-none-elf-gcc', '-march=rv32im', '-mabi=ilp32', '-O0', '-fno-builtin', path, '-o', elf])
        dis = self.run(['riscv-none-elf-objdump', '-d', elf]).stdout
        self.check_integer_isa(dis)
        (self.output / 'direct-libgcc.dis').write_text(dis)
        p = self.run(['spike', '--isa=rv32im_zicsr_zicntr', self.pk, elf])
        (self.output / 'direct-libgcc.log').write_text(p.stdout + p.stderr)
        answers = {name: int(bits, 16) for name, bits in re.findall(r'^(\w+) ([0-9a-f]{8})$', p.stdout, re.M)}
        if len(answers) != len(selected):
            raise RuntimeError('missing direct libgcc results')
        return answers


def function_body(assembly, name, ordinal):
    # Export strings need not be assembler symbols. Resolve the function through
    # the runtime's table; this generated module exports every function in order.
    exports = re.findall(r'^\s*\.word\s+\.L[\w.$]+,\s*([\w.$]+),\s*\d+,\s*[01]\s*$',
                         assembly, re.M)
    symbol = exports[ordinal] if ordinal < len(exports) else name
    match = re.search(r'^\s*' + re.escape(symbol) + r':\s*\n(.*?)^\s*\.size\s+'
                      + re.escape(symbol) + r'\s*,', assembly, re.M | re.S)
    if not match:
        raise RuntimeError(f'cannot find assembly function {name!r}')
    return match[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--compiler', type=Path, default=ROOT / 'target/debug/wat2rv')
    parser.add_argument('--output-dir', type=Path)
    parser.add_argument('--pk', type=Path, default=Path('/opt/riscv/riscv-none-elf/bin/pk'))
    parser.add_argument('--only', default='', help='comma-separated case names')
    parser.add_argument('--jobs', type=int, default=4)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error('--jobs must be positive')
    compiler = args.compiler.resolve()
    if not compiler.is_file():
        parser.error(f'compiler not found: {compiler}; build the Rust binary first')
    for tool in ('riscv-none-elf-gcc', 'riscv-none-elf-objdump', 'spike'):
        if not shutil.which(tool):
            parser.error(f'{tool} is unavailable; run inside wat2rv-toolchain:local (see README)')
    if not args.pk.is_file():
        parser.error(f'pk not found: {args.pk}')
    output = args.output_dir.resolve() if args.output_dir else Path(tempfile.mkdtemp(prefix='wat2rv-folding-'))
    output.mkdir(parents=True, exist_ok=True)
    runner = Runner(output, args.pk)
    cases = build_cases()
    if args.only:
        names = set(args.only.split(','))
        missing = names - {case.name for case in cases}
        if missing:
            parser.error(f'unknown cases: {", ".join(sorted(missing))}')
        cases = [case for case in cases if case.name in names]
    print(f'Artifacts: {output}', flush=True)
    try:
        wat = '(module\n' + '\n'.join(
            f'(func (export "{case.name}") '
            + ''.join(f'(param {ty}) ' for ty in case.params)
            + f'(result {case.result}) {case.locals} {case.body})' for case in cases) + '\n)\n'
        source = output / 'folding.wat'
        source.write_text(wat)
        (output / 'cases.json').write_text(json.dumps([asdict(case) for case in cases], indent=2) + '\n')
        if shutil.which('wat2wasm'):
            runner.run(['wat2wasm', source, '-o', output / 'folding.wasm'])
        assemblies, binaries, counts = {}, {}, {}
        for mode in ('no-fold', 'fold'):
            asm = output / (mode + '.s')
            runner.run([compiler, source, '--' + mode, '-o', asm])
            assemblies[mode] = asm.read_text()
            binaries[mode] = runner.build(mode, asm)
            for ordinal, case in enumerate(cases):
                body = function_body(assemblies[mode], case.name, ordinal)
                counts[mode, case.name] = dict(
                    calls=re.findall(r'^\s*call\s+([\w.$]+)', body, re.M),
                    sign_ops=len(re.findall(r'^\s*(?:xor|and)\s+', body, re.M)))
        direct = runner.direct_libgcc(cases)

        jobs = [(case, inputs) for case in cases for inputs in case.inputs]
        def execute(job):
            case, inputs = job
            off, off_instret = runner.spike(binaries['no-fold'], case.name, inputs)
            on, on_instret = runner.spike(binaries['fold'], case.name, inputs)
            errors = []
            if off != on:
                errors.append('fold changes result bits')
            if off != case.expected or on != case.expected:
                errors.append(f'expected 0x{case.expected:08x}')
            if case.name in direct and (off != direct[case.name] or on != direct[case.name]):
                errors.append(f'libgcc returned 0x{direct[case.name]:08x}')
            for mode, want_calls, want_sign in [('no-fold', case.off_calls, case.off_sign_ops),
                                               ('fold', case.on_calls, 0)]:
                actual = counts[mode, case.name]
                if Counter(actual['calls']) != Counter(want_calls):
                    errors.append(f'{mode} calls {actual["calls"]}, expected {list(want_calls)}')
                if actual['sign_ops'] != want_sign:
                    errors.append(f'{mode} has {actual["sign_ops"]} sign operations, expected {want_sign}')
            return dict(name=case.name, inputs=[f'0x{x:08x}' for x in inputs],
                        expected=f'0x{case.expected:08x}', off=f'0x{off:08x}', on=f'0x{on:08x}',
                        off_instret=off_instret, on_instret=on_instret,
                        off_calls=counts['no-fold', case.name]['calls'],
                        on_calls=counts['fold', case.name]['calls'], errors=errors)
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            results = list(pool.map(execute, jobs))
        libgcc_path = Path(runner.run(['riscv-none-elf-gcc', '-march=rv32im', '-mabi=ilp32', '-print-libgcc-file-name']).stdout.strip())
        metadata = dict(python=sys.version, compiler=str(compiler), compiler_sha256=hashlib.sha256(compiler.read_bytes()).hexdigest(),
                        gcc=runner.run(['riscv-none-elf-gcc', '--version']).stdout.splitlines()[0],
                        spike=runner.run(['spike', '--help'], check=False).stderr.splitlines()[0],
                        libgcc=str(libgcc_path), libgcc_sha256=hashlib.sha256(libgcc_path.read_bytes()).hexdigest(),
                        pk_sha256=hashlib.sha256(args.pk.read_bytes()).hexdigest())
        (output / 'environment.json').write_text(json.dumps(metadata, indent=2) + '\n')
        (output / 'results.json').write_text(json.dumps(results, indent=2) + '\n')
        failures = [row for row in results if row['errors']]
        for row in failures[:10]:
            print(f'FAIL {row["name"]}: {"; ".join(row["errors"])}')
        summary = dict(cases=len(cases), paired_executions=len(results), spike_executions=2 * len(results),
                       direct_libgcc_cases=len(direct), failures=len(failures),
                       calls_without_folding=sum(len(counts['no-fold', c.name]['calls']) for c in cases),
                       calls_with_folding=sum(len(counts['fold', c.name]['calls']) for c in cases))
        (output / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
        print(json.dumps(summary, indent=2))
        for name in ('mul_exact', 'round_each_step', 'partial'):
            for row in results:
                if row['name'] == name:
                    print(f'{name}: {row["off"]} == {row["on"]}; instret {row["off_instret"]} -> {row["on_instret"]}; '
                          f'calls {len(row["off_calls"])} -> {len(row["on_calls"])}')
        return 1 if failures else 0
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1
    finally:
        (output / 'commands.json').write_text(json.dumps(runner.commands, indent=2) + '\n')


if __name__ == '__main__':
    sys.exit(main())
