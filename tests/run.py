"""Back-end tests: compile, run on Spike, compare bits with a Python reference.

    python3 tests/run.py [--fold] [--quick] [--only NAME[,NAME...]] [--wat]

Runs inside the toolchain Docker image (it re-runs itself there if Spike is
not on PATH). Expected results come from binary64 arithmetic rounded once to
f32 (see cases.py). A number is compared bit for bit; a NaN only has to be a
NaN. With --wat, each case that names an examples/ file is also compiled
through the real front end and must give the same results.
"""
import argparse
import itertools
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMAGE = os.environ.get('WAT2RV_IMAGE', 'wat2rv-toolchain:local')   # built from ./Dockerfile
PK = '/opt/riscv/riscv-none-elf/bin/pk'
BUILD = os.path.join(ROOT, 'build', 'tests')
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, 'tests'))

EDGES = [0x00000000, 0x80000000, 0x7F800000, 0xFF800000, 0x7FC00000,
         0x00000001, 0x7F7FFFFF, 0x3F800000, 0xC0000000, 0x40000000,
         0x40490FD0, 0x3F000000]                  # +-0, +-inf, NaN, subnormal, max, ...
I32S = [0, 1, 2, 5]
FLOAT_RE = re.compile(r'\s(f(add|sub|mul|div|sqrt|min|max|madd|msub|nmadd|nmsub|'
                      r'eq|lt|le|class|sgnj|sgnjn|sgnjx|mv|cvt)\.[a-z0-9.]+|'
                      r'flw|fsw|fld|fsd)\s')


def reexec_in_docker():
    cmd = ['docker', 'run', '--rm', '-v', f'{ROOT}:/work', '-w', '/work',
           IMAGE, 'python3', 'tests/run.py'] + sys.argv[1:]
    sys.exit(subprocess.call(cmd))


def inputs_for(case, quick):
    """All combinations of edge values (fewer for several parameters)."""
    if case.quick_inputs:
        return case.quick_inputs
    n = len(case.params)
    edges = EDGES if n == 1 and not quick else EDGES[:9] if not quick else EDGES[:7]
    pools = [edges if t == 'f32' else I32S for t in case.params]
    return list(itertools.product(*pools))


def build(name, asm):
    os.makedirs(BUILD, exist_ok=True)
    s, elf = (os.path.join(BUILD, name + ext) for ext in ('.s', '.elf'))
    with open(s, 'w') as f:
        f.write(asm)
    subprocess.run(['riscv-none-elf-gcc', '-march=rv32im', '-mabi=ilp32', '-O2',
                    s, os.path.join(ROOT, 'runtime', 'main.c'), '-o', elf],
                   check=True)
    dis = subprocess.run(['riscv-none-elf-objdump', '-d', elf], check=True,
                         capture_output=True, text=True).stdout
    bad = [l for l in dis.splitlines() if FLOAT_RE.search(l)]
    if bad:
        raise RuntimeError(f'{name}: float instruction in binary: {bad[0]}')
    return elf


def spike(elf, export, args):
    cmd = ['spike', '--isa=rv32im_zicsr_zicntr', PK, elf, export] + \
          [f'{a:x}' for a in args]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    m = re.search(r'result=(0x[0-9a-f]+|none)\s+instret=(\d+)', p.stdout)
    if not m:
        raise RuntimeError(f'bad output from Spike: {p.stdout!r} {p.stderr!r}')
    return (None if m.group(1) == 'none' else int(m.group(1), 16)), int(m.group(2))


def matches(expected, actual):
    if cases_mod.is_nan_bits(expected):
        return cases_mod.is_nan_bits(actual)
    return expected == actual


def run_case(case, elf, quick):
    grid = inputs_for(case, quick)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda a: spike(elf, case.export, a), grid))
    fails = []
    for args, (got, _) in zip(grid, results):
        want = case.ref(*args)
        if not matches(want, got):
            fails.append((args, want, got))
    return len(grid), fails, results[0][1] if results else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--fold', action='store_true')
    ap.add_argument('--quick', action='store_true')
    ap.add_argument('--wat', action='store_true')
    ap.add_argument('--only', default='')
    args = ap.parse_args()
    if shutil.which('spike') is None:
        reexec_in_docker()

    global cases_mod
    import cases as cases_mod
    from wat2rv import lower, emit, fold

    only = set(filter(None, args.only.split(',')))
    total_fail = 0
    print(f'{"case":<12}{"source":<7}{"runs":>6}{"fail":>6}{"instret(1st)":>14}')
    for case in cases_mod.build_cases():
        if only and case.name not in only:
            continue
        sources = [('tree', case.module)]
        if args.wat and case.wat:
            sources.append(('wat', None))
        for label, module in sources:
            if label == 'wat':
                path = os.path.join(ROOT, 'examples', case.wat)
                if not os.path.exists(path):
                    print(f'{case.name:<12}{"wat":<7} skipped: {case.wat} not found')
                    continue
                from wat2rv import main as driver
                asm = driver.compile_file(path, fold=args.fold)
            else:
                if args.fold:
                    module = fold.fold(module)
                asm = emit.emit_module(lower.lower_module(module))
            elf = build(f'{case.name}_{label}', asm)
            runs, fails, instret = run_case(case, elf, args.quick)
            total_fail += len(fails)
            print(f'{case.name:<12}{label:<7}{runs:>6}{len(fails):>6}{instret:>14}')
            for a, want, got in fails[:5]:
                shown = ' '.join(f'{x:08x}' for x in a)
                print(f'    FAIL args {shown}: want {want:#010x}, got '
                      f'{"none" if got is None else f"{got:#010x}"}')
    print('ALL PASSED' if total_fail == 0 else f'{total_fail} FAILURES')
    return 1 if total_fail else 0


if __name__ == '__main__':
    sys.exit(main())
