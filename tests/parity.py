"""Run the Rust compiler and the Python reference on the same Spike inputs."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from verify_elf import verify

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cases
from run import inputs_for
from wat2rv import emit, lower, main, tree


ISA = "rv32im_zicsr_zifencei_zicntr"
PK = Path("/opt/riscv/riscv-none-elf/bin/pk")
RESULT = re.compile(r"^result=(0x[0-9a-f]{8}|none)\s+instret=(\d+)$", re.MULTILINE)


def f32_literal(bits):
    sign = "-" if bits >> 31 else ""
    exponent = (bits >> 23) & 0xFF
    fraction = bits & 0x7FFFFF
    if exponent == 0xFF:
        return sign + (f"nan:0x{fraction:x}" if fraction else "inf")
    if exponent == 0:
        return f"{sign}0x0.{fraction << 1:06x}p-126"
    return f"{sign}0x1.{fraction << 1:06x}p{exponent - 127:+d}"


def declarations(kind, decls):
    return "".join(f" ({kind} {decl.name + ' ' if decl.name else ''}{decl.type})" for decl in decls)


def result_decl(ty):
    return f" (result {ty})" if ty else ""


def wat_body(body, depth):
    indent = "  " * depth
    for node in body:
        if isinstance(node, tree.Block):
            label = " " + node.label if node.label else ""
            yield f"{indent}{node.kind}{label}{result_decl(node.result)}"
            yield from wat_body(node.body, depth + 1)
            if node.else_body is not None:
                yield f"{indent}else"
                yield from wat_body(node.else_body, depth + 1)
            yield f"{indent}end"
        else:
            operand = f32_literal(node.imm) if node.op == "f32.const" else node.imm
            yield indent + node.op + (f" {operand}" if operand is not None else "")


def as_wat(module):
    lines = ["(module"]
    for func in module.funcs:
        name = " " + func.name if func.name else ""
        export = f' (export "{func.export}")' if func.export else ""
        lines.append(f"  (func{name}{export}{declarations('param', func.params)}"
                     f"{result_decl(func.result)}{declarations('local', func.locals)}")
        lines.extend(wat_body(func.body, 2))
        lines.append("  )")
    return "\n".join([*lines, ")", ""])


def checked(argv, timeout=60):
    result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"{argv[0]} failed ({result.returncode})\n{result.stderr}{result.stdout}")
    return result.stdout


def link(asm):
    elf = asm.with_suffix(".elf")
    checked(["riscv-none-elf-gcc", "-march=rv32im", "-mabi=ilp32", "-O2",
             str(asm), str(ROOT / "runtime/main.c"), "-o", str(elf)])
    verify(elf)
    return elf


def simulate(elf, export, args, pk):
    output = checked(["spike", f"--isa={ISA}", str(pk), str(elf), export,
                      *(f"{value:x}" for value in args)])
    match = RESULT.search(output)
    if not match:
        raise RuntimeError(f"Unexpected Spike output for {export}: {output!r}")
    raw, count = match.groups()
    return (None if raw == "none" else int(raw, 16)), int(count)


def run_case(case, wat, reference_asm, inputs, compiler, pk, work):
    rust = work / "rust.s"
    reference = work / "reference.s"
    checked([str(compiler), str(wat), "--no-fold", "-o", str(rust)])
    reference.write_text(reference_asm, encoding="utf-8")
    rust_elf, reference_elf = link(rust), link(reference)

    def compare(args):
        got, count = simulate(rust_elf, case.export, args, pk)
        expected, _ = simulate(reference_elf, case.export, args, pk)
        if got != expected:
            raise AssertionError(f"{case.name}{args}: Rust {got!r} != reference {expected!r}")
        return got, count

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(compare, inputs))
    first, instructions = results[0]
    bits = "none" if first is None else f"0x{first:08x}"
    print(f"{case.name:<12} {wat.name:<17} {len(results):>3} inputs  {bits}  instret={instructions}")
    return len(results)


def run(args):
    available = {case.name: case for case in cases.build_cases()}
    selected = args.only.split(",") if args.only else list(available)
    unknown = set(selected) - available.keys()
    if unknown:
        raise ValueError("unknown cases: " + ", ".join(sorted(unknown)))
    if not selected:
        raise ValueError("no cases selected")
    compiler = args.compiler.resolve(strict=True)
    pk = args.pk.resolve(strict=True)
    total = 0
    with tempfile.TemporaryDirectory(prefix="wat2rv-parity-") as tmp:
        work = Path(tmp)
        for name in selected:
            case = available[name]
            inputs = inputs_for(case, args.quick)
            path = work / "generated.wat"
            path.write_text(as_wat(case.module), encoding="utf-8")
            expected = emit.emit_module(lower.lower_module(case.module))
            total += run_case(case, path, expected, inputs, compiler, pk, work)
            if case.wat:
                path = ROOT / "examples" / case.wat
                total += run_case(case, path, main.compile_file(path), inputs, compiler, pk, work)
    print(f"Exact parity in {total} input comparisons")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=ROOT / "target/debug/wat2rv")
    parser.add_argument("--pk", type=Path, default=PK)
    parser.add_argument("--only", help="comma-separated case names")
    parser.add_argument("--quick", action="store_true")
    try:
        run(parser.parse_args())
    except (OSError, ValueError, RuntimeError, AssertionError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
