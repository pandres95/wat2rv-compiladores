"""Phase 2, parser: tokens -> syntax tree (tree.Module).

Recursive descent: one method per grammar rule.

  module := '(' 'module' [$id] func* ')'
  func   := '(' 'func' [$id] export* param* [result] local* instr* ')'
  instr  := plain | flat_block | folded
  folded := '(' op immediate? folded* ')'          e.g. (f32.add (local.get $a) (local.get $b))
          | '(' 'block'|'loop' [$label] [result] instr* ')'
          | '(' 'if' [$label] [result] folded* '(' 'then' instr* ')' ['(' 'else' instr* ')'] ')'
  flat_block := 'block'|'loop'|'if' [$label] [result] instr* ['else' instr*] 'end' [$label]

Folded and flat forms are both accepted. The tree always has the flat form:
for a folded expression the operands come first, then the operation, which is
the order the stack machine runs them.

Number literals are converted here (see literals.py); an f32 constant is
stored as its 32-bit pattern, an i32 constant as its 32-bit pattern too.
"""
from . import literals
from .errors import CompileError
from .lexer import (EOF, ID, KEYWORD, LPAREN, NUMBER, RPAREN, STRING, tokenize)
from .tree import VALTYPES, Block, Func, Instr, Module, Param

# Every plain instruction and what immediate it takes.
# 'i32' / 'f32': a constant; 'var': local name or index; 'func': function name or
# index; 'label': label name or depth; None: no immediate.
IMMEDIATE = {
    'i32.const': 'i32', 'f32.const': 'f32',
    'i32.add': None, 'i32.sub': None, 'i32.mul': None, 'i32.lt_s': None, 'i32.eq': None,
    'f32.add': None, 'f32.sub': None, 'f32.mul': None, 'f32.div': None,
    'f32.neg': None, 'f32.abs': None,
    'f32.eq': None, 'f32.ne': None, 'f32.lt': None, 'f32.gt': None, 'f32.le': None, 'f32.ge': None,
    'local.get': 'var', 'local.set': 'var', 'local.tee': 'var',
    'call': 'func',
    'br': 'label', 'br_if': 'label',
    'return': None,
}
BLOCK_KINDS = ('block', 'loop', 'if')


def describe(tok):
    """How a token is named in an error message."""
    if tok.kind == EOF:
        return 'end of file'
    if tok.kind == STRING:
        return f'string "{tok.text}"'
    return f"'{tok.text}'"


class Parser:
    def __init__(self, tokens):
        self.toks = tokens
        self.i = 0

    # --- token helpers -----------------------------------------------------

    def peek(self, offset=0):
        j = min(self.i + offset, len(self.toks) - 1)   # the last token is EOF
        return self.toks[j]

    def next(self):
        tok = self.peek()
        if tok.kind != EOF:
            self.i += 1
        return tok

    def fail(self, tok, message):
        raise CompileError(tok.pos, message, 'syntax')

    def expect(self, kind, what):
        tok = self.peek()
        if tok.kind != kind:
            self.fail(tok, f'expected {what}, found {describe(tok)}')
        return self.next()

    def expect_keyword(self, text):
        tok = self.peek()
        if tok.kind != KEYWORD or tok.text != text:
            self.fail(tok, f"expected '{text}', found {describe(tok)}")
        return self.next()

    def expect_rparen(self, open_tok):
        """Closing ')' for the '(' at open_tok."""
        tok = self.peek()
        if tok.kind != RPAREN:
            self.fail(tok, f"expected ')' to close the '(' at {open_tok.pos}, "
                           f"found {describe(tok)}")
        return self.next()

    def at_group(self, keyword):
        """True when the next two tokens are '(' keyword."""
        a, b = self.peek(), self.peek(1)
        return a.kind == LPAREN and b.kind == KEYWORD and b.text == keyword

    # --- module and function -------------------------------------------------

    def parse_module(self):
        lp = self.expect(LPAREN, "'(' to start the module")
        self.expect_keyword('module')
        if self.peek().kind == ID:
            self.next()                         # module name, not needed
        module = Module()
        while self.peek().kind == LPAREN:
            module.funcs.append(self.parse_func())
        self.expect_rparen(lp)
        tok = self.peek()
        if tok.kind != EOF:
            self.fail(tok, f'unexpected {describe(tok)} after the module')
        return module

    def parse_func(self):
        lp = self.expect(LPAREN, "'('")
        kw = self.expect_keyword('func')
        name = self.next().text if self.peek().kind == ID else None
        export, result = None, None
        params, locals_ = [], []
        stage = 0       # order in the header: export, param, result, local
        order = {'export': 0, 'param': 1, 'result': 2, 'local': 3}
        while (self.peek().kind == LPAREN and self.peek(1).kind == KEYWORD
               and self.peek(1).text in order):
            head = self.peek(1)
            if order[head.text] < stage:
                self.fail(head, f"'({head.text} ...)' is out of order: "
                                "use export, param, result, local")
            stage = order[head.text]
            if head.text == 'export':
                export = self.parse_export(export)
            elif head.text == 'param':
                params += self.parse_decl('param')
            elif head.text == 'local':
                locals_ += self.parse_decl('local')
            else:
                if result is not None:
                    self.fail(head, 'a function can have at most one result')
                result = self.parse_result()
        body = self.parse_body(())
        self.expect_rparen(lp)
        return Func(name, export, params, result, locals_, body, kw.pos)

    def parse_export(self, previous):
        lp = self.next()
        kw = self.next()
        if previous is not None:
            self.fail(kw, 'a function can have at most one export')
        name = self.expect(STRING, 'an export name in quotes').text
        self.expect_rparen(lp)
        return name

    def parse_valtype(self):
        tok = self.peek()
        if tok.kind == KEYWORD and tok.text in VALTYPES:
            return self.next().text
        if tok.kind == KEYWORD and tok.text in ('i64', 'f64', 'v128'):
            self.fail(tok, f"type '{tok.text}' is not supported (only i32 and f32)")
        self.fail(tok, f'expected a type (i32 or f32), found {describe(tok)}')

    def parse_result(self):
        """'(' 'result' type ')' -> type"""
        lp = self.next()
        self.next()
        t = self.parse_valtype()
        self.expect_rparen(lp)
        return t

    def parse_decl(self, kind):
        """'(' 'param'|'local' ($id type | type*) ')' -> [Param]"""
        lp = self.next()
        kw = self.next()
        out = []
        if self.peek().kind == ID:
            name = self.next()
            t = self.parse_valtype()
            out.append(Param(name.text, t, name.pos))
        else:
            while self.peek().kind != RPAREN:
                pos = self.peek().pos
                out.append(Param(None, self.parse_valtype(), pos))
        self.expect_rparen(lp)
        return out

    # --- instructions ---------------------------------------------------------

    def parse_body(self, stops):
        """Instructions up to ')' or one of the keywords in stops (not consumed)."""
        out = []
        while True:
            tok = self.peek()
            if tok.kind == LPAREN:
                self.parse_folded(out)
            elif tok.kind == KEYWORD and tok.text not in stops:
                self.parse_flat(out)
            elif tok.kind == KEYWORD or tok.kind == RPAREN or tok.kind == EOF:
                return out
            else:
                self.fail(tok, f'expected an instruction, found {describe(tok)}')

    def parse_flat(self, out):
        tok = self.peek()
        if tok.text in BLOCK_KINDS:
            out.append(self.parse_flat_block())
        else:
            out.append(self.parse_plain())

    def parse_plain(self):
        """op [immediate] -> Instr (the operands, if folded, are the caller's job)."""
        tok = self.next()
        op = tok.text
        if op in ('end', 'else'):
            self.fail(tok, f"'{op}' without a matching block")
        if op not in IMMEDIATE:
            self.fail(tok, f"unknown or unsupported instruction '{op}'")
        return Instr(op, self.parse_immediate(op, IMMEDIATE[op]), tok.pos)

    def parse_immediate(self, op, kind):
        if kind is None:
            return None
        tok = self.peek()
        if kind in ('i32', 'f32'):
            if tok.kind != NUMBER:
                self.fail(tok, f'{op} needs a number, found {describe(tok)}')
            self.next()
            try:
                return literals.i32_bits(tok.text) if kind == 'i32' else literals.f32_bits(tok.text)
            except ValueError as e:
                self.fail(tok, str(e))
        # var / func / label: a $name or an unsigned number
        what = {'var': 'local', 'func': 'function', 'label': 'label'}[kind]
        if tok.kind == ID:
            return self.next().text
        if tok.kind == NUMBER:
            self.next()
            try:
                return literals.parse_uint(tok.text)
            except ValueError as e:
                self.fail(tok, str(e))
        self.fail(tok, f'{op} needs a {what} $name or index, found {describe(tok)}')

    def parse_label_and_result(self):
        label = self.next().text if self.peek().kind == ID else None
        result = self.parse_result() if self.at_group('result') else None
        return label, result

    def parse_flat_block(self):
        kw = self.next()                        # block | loop | if
        label, result = self.parse_label_and_result()
        stops = ('end', 'else') if kw.text == 'if' else ('end',)
        body = self.parse_body(stops)
        else_body = None
        nxt = self.peek()
        if kw.text == 'if' and nxt.kind == KEYWORD and nxt.text == 'else':
            self.next()
            self.check_repeated_label(label)
            else_body = self.parse_body(('end',))
            nxt = self.peek()
        if nxt.kind != KEYWORD or nxt.text != 'end':
            self.fail(nxt, f"expected 'end' to close the '{kw.text}' at {kw.pos}, "
                           f"found {describe(nxt)}")
        self.next()
        self.check_repeated_label(label)
        return Block(kw.text, label, result, body, else_body, kw.pos)

    def check_repeated_label(self, label):
        """After 'end' or 'else' a block may repeat its own $label."""
        tok = self.peek()
        if tok.kind == ID:
            if tok.text != label:
                self.fail(tok, f"label {tok.text} does not match the block's label {label}")
            self.next()

    def parse_folded(self, out):
        """'(' ... ')' -> appends the flat instructions to out."""
        lp = self.expect(LPAREN, "'('")
        kw = self.peek()
        if kw.kind != KEYWORD:
            self.fail(kw, f'expected an instruction, found {describe(kw)}')
        if kw.text in ('block', 'loop'):
            self.next()
            label, result = self.parse_label_and_result()
            body = self.parse_body(())
            self.expect_rparen(lp)
            out.append(Block(kw.text, label, result, body, None, kw.pos))
        elif kw.text == 'if':
            self.next()
            label, result = self.parse_label_and_result()
            while self.peek().kind == LPAREN and not self.at_group('then'):
                self.parse_folded(out)          # the condition runs before the 'if'
            then_body = self.parse_arm('then')
            else_body = self.parse_arm('else') if self.at_group('else') else None
            self.expect_rparen(lp)
            out.append(Block('if', label, result, then_body, else_body, kw.pos))
        else:
            instr = self.parse_plain()
            while self.peek().kind == LPAREN:
                self.parse_folded(out)          # operands first
            self.expect_rparen(lp)
            out.append(instr)

    def parse_arm(self, word):
        """'(' 'then'|'else' instr* ')'"""
        if not self.at_group(word):
            self.fail(self.peek(), f"expected '({word} ...)', found {describe(self.peek())}")
        lp = self.next()
        self.next()
        body = self.parse_body(())
        self.expect_rparen(lp)
        return body


def parse(src_or_tokens):
    """Parse source text (or a token list) into a tree.Module."""
    tokens = tokenize(src_or_tokens) if isinstance(src_or_tokens, str) else src_or_tokens
    return Parser(tokens).parse_module()
