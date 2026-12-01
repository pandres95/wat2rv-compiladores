"""Syntax tree shared by every phase (the contract between front end and back end).

The parser accepts the flat (linear) instruction form and the folded
S-expression form, and always produces the flat form below: a function body
is a list of Instr in execution order. Structured control (block, loop, if)
nests its own bodies.

Values travel as raw bits: an f32 immediate is stored as its 32-bit pattern
(int 0..2**32-1), never as a Python float, so no phase can change its bits.
"""
from dataclasses import dataclass, field
from typing import Optional, Union

VALTYPES = ('i32', 'f32')


@dataclass
class Pos:
    line: int
    col: int

    def __str__(self):
        return f'{self.line}:{self.col}'


@dataclass
class Instr:
    """A plain instruction: op is the full name ('f32.add', 'local.get', 'call',
    'br_if', ...). imm is its immediate, if any:
      - i32.const / f32.const: int bit pattern (f32: IEEE 754 binary32 bits)
      - local.get/set/tee: name ('$x') or index (int), as written
      - call: name ('$f') or index (int)
      - br / br_if: label name ('$l') or depth (int)
    """
    op: str
    imm: Union[int, str, None]
    pos: Pos
    # Filled by the checker: the resolved number for a named immediate
    # (local index, function index, or branch depth). None until then.
    idx: Optional[int] = None


@dataclass
class Block:
    """block / loop / if. For 'if', then_body is body and else_body may be set.
    result: the block's result type or None."""
    kind: str                      # 'block' | 'loop' | 'if'
    label: Optional[str]
    result: Optional[str]
    body: list
    else_body: Optional[list]
    pos: Pos


@dataclass
class Param:
    name: Optional[str]            # '$x' or None
    type: str
    pos: Pos


@dataclass
class Func:
    name: Optional[str]            # '$f' or None
    export: Optional[str]          # export name, or None
    params: list                   # [Param]
    result: Optional[str]          # one result type at most
    locals: list                   # [Param]
    body: list                     # [Instr | Block]
    pos: Pos


@dataclass
class Module:
    funcs: list = field(default_factory=list)   # [Func]
