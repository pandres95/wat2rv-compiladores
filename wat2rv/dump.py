"""Printers for the front-end phases (what the course video shows).

  dump_tokens(tokens)   one line per token:  line:col KIND text
  dump_tree(module)     the syntax tree, indented
  dump_symbols(symbols) symbol tables, one per function
  dump_trace(symbols)   the type stack after each instruction

Each returns a string. Nothing here changes the tree.
"""
import struct

from .lexer import EOF, STRING
from .tree import Block


def f32_value(bits):
    """Bits -> readable decimal, for display only."""
    return f'{struct.unpack("<f", struct.pack("<I", bits))[0]:.9g}'


def instr_text(instr):
    """One instruction as text: 'f32.const 0x40490fd0 (3.14159012)', 'local.get $r (0)'."""
    if instr.op == 'f32.const':
        return f'f32.const 0x{instr.imm:08x} ({f32_value(instr.imm)})'
    if instr.op == 'i32.const':
        signed = instr.imm - 2**32 if instr.imm >= 2**31 else instr.imm
        return f'i32.const {signed}'
    if instr.imm is None:
        return instr.op
    text = f'{instr.op} {instr.imm}'
    if instr.idx is not None and isinstance(instr.imm, str):
        text += f' (index {instr.idx})'
    return text


# --- tokens ----------------------------------------------------------------

def dump_tokens(tokens):
    lines = []
    for t in tokens:
        if t.kind == EOF:
            text = ''
        elif t.kind == STRING:
            text = f'"{t.text}"'
        else:
            text = t.text
        lines.append(f'{str(t.pos):>7}  {t.kind:<8} {text}'.rstrip())
    return '\n'.join(lines)


# --- tree ------------------------------------------------------------------

def dump_tree(module):
    lines = ['Module']
    for f in module.funcs:
        head = f'Func {f.name or "(anonymous)"}'
        if f.export is not None:
            head += f'  export "{f.export}"'
        lines.append(f'  {head}   [{f.pos}]')
        for p in f.params:
            lines.append(f'    param  {p.name or "-":<8} {p.type}')
        if f.result:
            lines.append(f'    result {f.result}')
        for p in f.locals:
            lines.append(f'    local  {p.name or "-":<8} {p.type}')
        lines.append('    body')
        _body(f.body, 3, lines)
    return '\n'.join(lines)


def _body(body, depth, lines):
    pad = '  ' * depth
    for node in body:
        if isinstance(node, Block):
            head = node.kind + (f' {node.label}' if node.label else '')
            if node.result:
                head += f' (result {node.result})'
            lines.append(f'{pad}{head}   [{node.pos}]')
            _body(node.body, depth + 1, lines)
            if node.else_body is not None:
                lines.append(f'{pad}else')
                _body(node.else_body, depth + 1, lines)
        else:
            lines.append(f'{pad}{instr_text(node):<44} [{node.pos}]')


# --- symbols ---------------------------------------------------------------

def dump_symbols(symbols):
    lines = ['Functions', '  index  name      export     params        result']
    for f in symbols.funcs:
        lines.append(f'  {f.index:<6} {f.name or "-":<9} {(chr(34) + f.export + chr(34)) if f.export is not None else "-":<10} '
                     f'{", ".join(f.params) or "-":<13} {f.result or "-"}')
    for f in symbols.funcs:
        lines.append('')
        lines.append(f'Function {f.label()}: locals by index and name')
        lines.append('  index  name      kind    type')
        for v in f.vars:
            lines.append(f'  {v.index:<6} {v.name or "-":<9} {v.kind:<7} {v.type}')
        if not f.vars:
            lines.append('  (none)')
    return '\n'.join(lines)


# --- type trace ------------------------------------------------------------

def dump_trace(symbols):
    lines = []
    for f in symbols.funcs:
        if lines:
            lines.append('')
        lines.append(f'Function {f.label()}: type stack after each instruction')
        for e in f.trace:
            stack = '[' + ' '.join(e.stack) + ']'
            lines.append(f'  {str(e.pos):>6}  {"  " * e.depth}{e.text:<{max(1, 44 - 2 * e.depth)}} {stack}')
    return '\n'.join(lines)
