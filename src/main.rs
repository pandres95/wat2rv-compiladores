use std::{env, ffi::OsString, fs, path::PathBuf, process::ExitCode};
use wat2rv::{CompileOptions, compile};

const USAGE: &str = "Usage: wat2rv FILE.wat [-o OUT.s] [--fold|--no-fold]\n\
    [--dump tokens,tree,symbols,ir,asm]";

struct Args {
    input: PathBuf,
    output: Option<PathBuf>,
    options: CompileOptions,
}

fn parse_args(args: impl IntoIterator<Item = OsString>) -> Result<Option<Args>, String> {
    let (mut input, mut output) = (None, None);
    let mut options = CompileOptions::default();
    let mut args = args.into_iter();
    while let Some(arg) = args.next() {
        match arg.to_str() {
            Some("-h" | "--help") => return Ok(None),
            Some("--fold") => options.fold = true,
            Some("--no-fold") => options.fold = false,
            Some("-o") => output = Some(args.next().ok_or("-o requires a path")?.into()),
            Some("--dump") => {
                let names = args.next().ok_or("--dump requires a list of views")?;
                for name in names.to_str().ok_or("invalid --dump list")?.split(',') {
                    match name.trim() {
                        "tokens" => options.tokens = true,
                        "tree" | "ast" => options.tree = true,
                        "symbols" => options.symbols = true,
                        "ir" => options.ir = true,
                        "asm" => options.asm = true,
                        other => return Err(format!("unknown view {other:?}")),
                    }
                }
            }
            Some(flag) if flag.starts_with('-') => return Err(format!("unknown option {flag}")),
            _ if input.is_none() => input = Some(arg.into()),
            _ => return Err("expected exactly one input file".into()),
        }
    }
    let input = input.ok_or("missing input file")?;
    Ok(Some(Args {
        input,
        output,
        options,
    }))
}

fn run(args: Args) -> Result<(), String> {
    let source = fs::read_to_string(&args.input)
        .map_err(|error| format!("{}: {error}", args.input.display()))?;
    let result = compile(&source, &args.options)
        .map_err(|error| format!("{}:{error}", args.input.display()))?;
    for (label, dump) in &result.dumps {
        println!("== {label} ==\n{}\n", dump.trim_end());
    }
    if let Some(output) = args.output {
        fs::write(&output, result.asm).map_err(|error| format!("{}: {error}", output.display()))?;
    } else if result.dumps.is_empty() {
        print!("{}", result.asm);
    }
    Ok(())
}

fn main() -> ExitCode {
    match parse_args(env::args_os().skip(1)) {
        Ok(Some(args)) => match run(args) {
            Ok(()) => ExitCode::SUCCESS,
            Err(error) => {
                eprintln!("{error}");
                ExitCode::FAILURE
            }
        },
        Ok(None) => {
            println!("{USAGE}");
            ExitCode::SUCCESS
        }
        Err(error) => {
            eprintln!("wat2rv: {error}\n{USAGE}");
            ExitCode::from(2)
        }
    }
}
