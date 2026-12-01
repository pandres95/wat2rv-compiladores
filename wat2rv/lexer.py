"""Phase 1, lexer: source text -> list of tokens.

Token kinds:
  LPAREN  (          RPAREN  )
  KEYWORD module, func, f32.add, local.get, i32, ...
  ID      $name
  NUMBER  42  -7  0xFF  3.14  1e10  0x1.8p1  inf  -inf  nan  nan:0x200000
  STRING  "name"     (text holds the decoded characters)
  EOF     end of input (always the last token)

Every token has a Pos (line and column, both starting at 1).
Comments are skipped: ';;' to the end of the line, and '(; ... ;)' (these
can nest). The lexer only checks that a number LOOKS like a number; the
parser converts it to its value.
"""
import re
from dataclasses import dataclass

from .errors import CompileError
from .tree import Pos

LPAREN, RPAREN, KEYWORD, ID, NUMBER, STRING, EOF = (
    'LPAREN', 'RPAREN', 'KEYWORD', 'ID', 'NUMBER', 'STRING', 'EOF')

# Characters that can be part of a word (keyword, $id or number).
WORD_CHARS = set('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.+-:$')

NUMBER_START = re.compile(r'^[+-]?(\d|inf$|nan($|:))')
KEYWORD_RE = re.compile(r'^[a-z][a-z0-9_.]*$')

ESCAPES = {'n': '\n', 't': '\t', '\\': '\\', '"': '"', "'": "'"}


@dataclass
class Token:
    kind: str
    text: str
    pos: Pos


class Lexer:
    def __init__(self, src):
        self.src = src
        self.i = 0          # index of the next character
        self.line = 1
        self.col = 1

    def here(self):
        return Pos(self.line, self.col)

    def advance(self):
        """Consume one character, keeping line and column up to date."""
        ch = self.src[self.i]
        self.i += 1
        if ch == '\n':
            self.line += 1
            self.col = 1
        else:
            self.col += 1
        return ch

    def peek(self, offset=0):
        j = self.i + offset
        return self.src[j] if j < len(self.src) else ''

    def tokens(self):
        out = []
        while True:
            self.skip_blanks_and_comments()
            if self.i >= len(self.src):
                out.append(Token(EOF, '', self.here()))
                return out
            ch = self.peek()
            pos = self.here()
            if ch == '(':
                self.advance()
                out.append(Token(LPAREN, '(', pos))
            elif ch == ')':
                self.advance()
                out.append(Token(RPAREN, ')', pos))
            elif ch == '"':
                out.append(self.string())
            elif ch in WORD_CHARS:
                out.append(self.word())
            else:
                raise CompileError(pos, f'invalid character {ch!r}', 'lexical')

    def skip_blanks_and_comments(self):
        while self.i < len(self.src):
            ch = self.peek()
            if ch in ' \t\r\n':
                self.advance()
            elif ch == ';' and self.peek(1) == ';':
                while self.i < len(self.src) and self.peek() != '\n':
                    self.advance()
            elif ch == '(' and self.peek(1) == ';':
                self.block_comment()
            else:
                return

    def block_comment(self):
        start = self.here()
        self.advance()
        self.advance()                      # the '(;'
        depth = 1
        while depth > 0:
            if self.i >= len(self.src):
                raise CompileError(start, "unterminated block comment '(;'", 'lexical')
            if self.peek() == '(' and self.peek(1) == ';':
                self.advance()
                self.advance()
                depth += 1
            elif self.peek() == ';' and self.peek(1) == ')':
                self.advance()
                self.advance()
                depth -= 1
            else:
                self.advance()

    def string(self):
        start = self.here()
        self.advance()                      # opening quote
        chars = []
        while True:
            if self.i >= len(self.src) or self.peek() == '\n':
                raise CompileError(start, 'unterminated string', 'lexical')
            ch = self.advance()
            if ch == '"':
                return Token(STRING, ''.join(chars), start)
            if ch != '\\':
                chars.append(ch)
                continue
            # escape sequence
            epos = self.here()
            if self.i >= len(self.src):
                raise CompileError(start, 'unterminated string', 'lexical')
            e = self.advance()
            if e in ESCAPES:
                chars.append(ESCAPES[e])
            elif e in '0123456789abcdefABCDEF' and self.peek() in '0123456789abcdefABCDEF' and self.peek():
                chars.append(chr(int(e + self.advance(), 16)))
            else:
                raise CompileError(epos, f'invalid escape \\{e}', 'lexical')

    def word(self):
        pos = self.here()
        chars = []
        while self.i < len(self.src) and self.peek() in WORD_CHARS:
            chars.append(self.advance())
        text = ''.join(chars)
        if text[0] == '$':
            if len(text) == 1 or '$' in text[1:]:
                raise CompileError(pos, f'invalid identifier {text!r}', 'lexical')
            return Token(ID, text, pos)
        if NUMBER_START.match(text):
            return Token(NUMBER, text, pos)
        if KEYWORD_RE.match(text):
            return Token(KEYWORD, text, pos)
        raise CompileError(pos, f'invalid token {text!r}', 'lexical')


def tokenize(src):
    return Lexer(src).tokens()
