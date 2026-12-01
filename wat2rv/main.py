"""Command line driver: wires the phases together.

    python3 -m wat2rv FILE.wat [-o out.s] [--dump tokens,tree,symbols,ir,asm]
                               [--fold | --no-fold]

Phases: lexer -> parser -> checker -> (fold) -> lower -> emit.
Errors are printed as  file:line:col: message  and the exit status is 1.
"""
import argparse
import sys

from . import emit, errors, fold as fold_pass, lower

DUMPS = ('tokens', 'tree', 'symbols', 'ir', 'asm')


def section(title, text, out):
    print(f'== {title} ==', file=out)
    print(str(text).rstrip(), file=out)
    print(file=out)


def compile_text(text, dumps=(), fold=False, out=sys.stdout):
    """Source text -> assembly text. Dumps go to `out`."""
    try:
        from . import check, dump, lexer, parser
    except ImportError as e:
        sys.exit(f'wat2rv: the front end is not available yet ({e}).')
    tokens = lexer.tokenize(text)
    if 'tokens' in dumps:
        section('tokens', dump.dump_tokens(tokens), out)
    module = parser.parse(tokens)
    if 'tree' in dumps:
        section('tree', dump.dump_tree(module), out)
    symbols = check.check(module)       # also fills Instr.idx for the back end
    if 'symbols' in dumps:
        section('symbols', dump.dump_symbols(symbols), out)
        section('type stack', dump.dump_trace(symbols), out)
    if fold:
        module = fold_pass.fold(module)
        if 'tree' in dumps:
            section('tree after folding', dump.dump_tree(module), out)
    ir = lower.lower_module(module)
    if 'ir' in dumps:
        section('ir', lower.format_ir(ir), out)
    asm = emit.emit_module(ir)
    if 'asm' in dumps:
        section('asm', asm, out)
    return asm


def compile_file(path, dumps=(), fold=False, out=sys.stdout):
    with open(path, encoding='utf-8') as f:
        return compile_text(f.read(), dumps, fold, out)


def error_text(e, path):
    """Format an error as file:line:col: message."""
    pos = getattr(e, 'pos', None)
    if pos is None:
        return f'{path}: {e}'
    if hasattr(e, 'format'):
        return e.format(path)
    return f'{path}:{pos.line}:{pos.col}: {getattr(e, "message", e)}'


def main(argv=None):
    ap = argparse.ArgumentParser(prog='wat2rv',
                                 description='WAT (f32 subset) to RV32IM assembly')
    ap.add_argument('file', help='input .wat file')
    ap.add_argument('-o', dest='output', help='write assembly to this file')
    ap.add_argument('--dump', default='',
                    help='comma list of: ' + ','.join(DUMPS))
    ap.add_argument('--fold', dest='fold', action='store_true',
                    help='run constant folding')
    ap.add_argument('--no-fold', dest='fold', action='store_false',
                    help='do not fold (default)')
    ap.set_defaults(fold=False)
    args = ap.parse_args(argv)

    dumps = {d.strip() for d in args.dump.split(',') if d.strip()}
    if 'ast' in dumps:
        dumps.add('tree')
    unknown = dumps - set(DUMPS) - {'ast'}
    if unknown:
        ap.error(f'unknown --dump name(s): {", ".join(sorted(unknown))}')

    try:
        asm = compile_file(args.file, dumps, args.fold)
    except (errors.CompileError, lower.BackendError) as e:
        print(error_text(e, args.file), file=sys.stderr)
        return 1
    except OSError as e:
        print(f'{args.file}: {e.strerror}', file=sys.stderr)
        return 1

    if args.output:
        with open(args.output, 'w', encoding='utf-8') as f:
            f.write(asm)
    elif not dumps:
        sys.stdout.write(asm)
    return 0


if __name__ == '__main__':
    sys.exit(main())
