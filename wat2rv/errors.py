"""Errors shared by every front-end phase.

A CompileError always carries the source position (line and column) where the
problem was noticed, so the message can point at the exact place.
"""


class CompileError(Exception):
    def __init__(self, pos, message, phase='error'):
        # phase tells which stage found it: 'lexical', 'syntax', 'type', 'symbol'
        super().__init__(message)
        self.pos = pos
        self.message = message
        self.phase = phase

    def format(self, filename='<input>'):
        return f'{filename}:{self.pos.line}:{self.pos.col}: {self.phase} error: {self.message}'

    def __str__(self):
        return self.format()
