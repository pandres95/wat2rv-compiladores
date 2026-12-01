pub mod backend;
pub mod fold;
pub mod frontend;
pub mod model;

use model::Diagnostic;

#[derive(Default)]
pub struct CompileOptions {
    pub fold: bool,
    pub tokens: bool,
    pub tree: bool,
    pub symbols: bool,
    pub ir: bool,
    pub asm: bool,
}

pub struct Compilation {
    pub asm: String,
    pub dumps: Vec<(&'static str, String)>,
}

pub fn compile(source: &str, options: &CompileOptions) -> Result<Compilation, Diagnostic> {
    let (mut module, tokens) = frontend::parse(source, options.tokens)?;
    let mut dumps = Vec::new();
    if options.tokens {
        dumps.push(("tokens", tokens));
    }
    if options.tree {
        dumps.push(("tree", frontend::tree(&module)));
    }
    let symbols = frontend::validate(&mut module, options.symbols)?;
    if options.symbols {
        dumps.push(("symbols and type stack", symbols));
    }
    if options.fold {
        fold::fold(&mut module);
        if options.tree {
            dumps.push(("tree after folding", frontend::tree(&module)));
        }
    }
    let ir = backend::lower(&module)?;
    if options.ir {
        dumps.push(("ir", backend::dump_ir(&ir)));
    }
    let asm = backend::emit(&ir)?;
    if options.asm {
        dumps.push(("asm", asm.clone()));
    }
    Ok(Compilation { asm, dumps })
}
