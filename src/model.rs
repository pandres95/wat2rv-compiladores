use std::fmt;

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub struct Pos {
    pub line: usize,
    pub column: usize,
}

impl fmt::Display for Pos {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}:{}", self.line, self.column)
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Diagnostic {
    pub phase: &'static str,
    pub pos: Pos,
    pub message: String,
}

impl Diagnostic {
    pub fn new(phase: &'static str, pos: Pos, message: impl Into<String>) -> Self {
        Self {
            phase,
            pos,
            message: message.into(),
        }
    }
}

impl fmt::Display for Diagnostic {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}: {}: {}", self.pos, self.phase, self.message)
    }
}

impl std::error::Error for Diagnostic {}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ValType {
    I32,
    F32,
}

impl fmt::Display for ValType {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::I32 => "i32",
            Self::F32 => "f32",
        })
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub enum Index {
    Number(u32),
    Name(String),
}

impl fmt::Display for Index {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Number(index) => index.fmt(f),
            Self::Name(name) => name.fmt(f),
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum IntOp {
    Add,
    Sub,
    Mul,
    Eq,
    Ne,
    LtS,
    GtS,
    LeS,
    GeS,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum FpBinOp {
    Add,
    Sub,
    Mul,
    Div,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum FpUnaryOp {
    Neg,
    Abs,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum CompareOp {
    Eq,
    Ne,
    Lt,
    Gt,
    Le,
    Ge,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub enum Op {
    I32Const(u32),
    F32Const(u32),
    I32Bin(IntOp),
    I32Eqz,
    F32Bin(FpBinOp),
    F32Unary(FpUnaryOp),
    F32Compare(CompareOp),
    LocalGet(Index),
    LocalSet(Index),
    LocalTee(Index),
    Call(Index),
    Br(Index),
    BrIf(Index),
    Return,
    Drop,
    Nop,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Instr {
    pub op: Op,
    pub pos: Pos,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum BlockKind {
    Block,
    Loop,
    If,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Block {
    pub kind: BlockKind,
    pub label: Option<String>,
    pub result: Option<ValType>,
    pub body: Vec<Node>,
    pub else_body: Option<Vec<Node>>,
    pub pos: Pos,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub enum Node {
    Instr(Instr),
    Block(Block),
}

impl Node {
    pub fn pos(&self) -> Pos {
        match self {
            Self::Instr(instr) => instr.pos,
            Self::Block(block) => block.pos,
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Local {
    pub name: Option<String>,
    pub ty: ValType,
    pub pos: Pos,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Function {
    pub name: Option<String>,
    pub export: Option<String>,
    pub params: Vec<Local>,
    pub result: Option<ValType>,
    pub locals: Vec<Local>,
    pub body: Vec<Node>,
    pub pos: Pos,
}

#[derive(Clone, Debug, Default, Eq, PartialEq)]
pub struct Module {
    pub funcs: Vec<Function>,
}
