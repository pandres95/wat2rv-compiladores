"""Check for float encodings in every instruction disassembled from an ELF."""
import re
import subprocess
import sys


INSTRUCTION = re.compile(r"^\s*[0-9a-f]+:\s+([0-9a-f]+)\s+(\S+)")
FLOAT_OPCODES = {0x07, 0x27, 0x43, 0x47, 0x4B, 0x4F, 0x53}


def verify(elf):
    listing = subprocess.run(
        ["riscv-none-elf-objdump", "-d", "-M", "no-aliases", str(elf)],
        check=True, capture_output=True, text=True,
    ).stdout
    if "file format elf32-littleriscv" not in listing:
        raise ValueError(f"{elf}: expected a little-endian RV32 ELF")
    count = 0
    for line in listing.splitlines():
        match = INSTRUCTION.match(line)
        if not match:
            continue
        word, mnemonic = match.groups()
        if len(word) != 8 or mnemonic.startswith("."):
            raise ValueError(f"{elf}: unexpected instruction encoding: {line.strip()}")
        if int(word, 16) & 0x7F in FLOAT_OPCODES:
            raise ValueError(f"{elf}: floating-point opcode: {line.strip()}")
        count += 1
    if not count:
        raise ValueError(f"{elf}: disassembly contains no instructions")
    return count


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: verify_elf.py FILE.elf")
    try:
        verify(sys.argv[1])
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
