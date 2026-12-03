//! Constant folding on the checked postfix tree.
//!
//! Each arithmetic operation is evaluated as Rust `f32`, then stored as bits
//! before the next operation. No binary64 intermediate or reassociation is used.
//! Arithmetic NaNs are normalized to the result observed in the course's RV32IM
//! libgcc (0x7fc00000); this is a target choice, not a WebAssembly requirement.
//! `neg` and `abs` instead preserve all payload bits and only change the sign.
//!
//! Sources: https://doc.rust-lang.org/std/primitive.f32.html
//! https://webassembly.github.io/spec/core/exec/numerics.html
//! https://gcc.gnu.org/onlinedocs/gccint/Soft-float-library-routines.html

use crate::model::{CompareOp, FpBinOp, FpUnaryOp, Instr, Module, Node, Op};

/// The NaN the soft-float runtime (libgcc on RISC-V) returns, so a folded
/// NaN has the same bits as the call it replaces.
const CANONICAL_NAN: u32 = 0x7fc0_0000;

/// Replace contiguous constant producers of pure f32 operations in place.
///
/// Blocks and both `if` arms are processed independently. Other instructions
/// remain barriers: the pass never moves a value across calls, local writes,
/// control flow, or even a `nop`. Replacement constants use the operation's
/// source position; every surviving instruction keeps its original position.
pub fn fold(module: &mut Module) {
    for function in &mut module.funcs {
        fold_body(&mut function.body);
    }
}

fn fold_body(body: &mut Vec<Node>) {
    let mut out = Vec::with_capacity(body.len());
    for node in std::mem::take(body) {
        match node {
            Node::Block(mut block) => {
                fold_body(&mut block.body);
                if let Some(else_body) = &mut block.else_body {
                    fold_body(else_body);
                }
                out.push(Node::Block(block));
            }
            Node::Instr(instr) => {
                let replacement =
                    match instr.op {
                        Op::F32Bin(op) => last_two_constants(&out)
                            .map(|(a, b)| (2, Op::F32Const(binary(op, a, b)))),
                        Op::F32Compare(op) => last_two_constants(&out)
                            .map(|(a, b)| (2, Op::I32Const(compare(op, a, b)))),
                        Op::F32Unary(op) => last_constant(&out).map(|bits| {
                            let bits = match op {
                                FpUnaryOp::Neg => bits ^ 0x8000_0000,
                                FpUnaryOp::Abs => bits & 0x7fff_ffff,
                            };
                            (1, Op::F32Const(bits))
                        }),
                        _ => None,
                    };
                if let Some((consumed, op)) = replacement {
                    out.truncate(out.len() - consumed);
                    out.push(Node::Instr(Instr { op, pos: instr.pos }));
                } else {
                    out.push(Node::Instr(instr));
                }
            }
        }
    }
    *body = out;
}

fn last_constant(nodes: &[Node]) -> Option<u32> {
    match nodes.last()? {
        Node::Instr(Instr {
            op: Op::F32Const(bits),
            ..
        }) => Some(*bits),
        _ => None,
    }
}

fn last_two_constants(nodes: &[Node]) -> Option<(u32, u32)> {
    let [
        ..,
        Node::Instr(Instr {
            op: Op::F32Const(a),
            ..
        }),
        Node::Instr(Instr {
            op: Op::F32Const(b),
            ..
        }),
    ] = nodes
    else {
        return None;
    };
    Some((*a, *b))
}

fn binary(op: FpBinOp, a: u32, b: u32) -> u32 {
    let (a, b) = (f32::from_bits(a), f32::from_bits(b));
    let result = match op {
        FpBinOp::Add => a + b,
        FpBinOp::Sub => a - b,
        FpBinOp::Mul => a * b,
        FpBinOp::Div => a / b,
    };
    if result.is_nan() {
        CANONICAL_NAN
    } else {
        result.to_bits()
    }
}

fn compare(op: CompareOp, a: u32, b: u32) -> u32 {
    let (a, b) = (f32::from_bits(a), f32::from_bits(b));
    u32::from(match op {
        CompareOp::Eq => a == b,
        CompareOp::Ne => a != b,
        CompareOp::Lt => a < b,
        CompareOp::Gt => a > b,
        CompareOp::Le => a <= b,
        CompareOp::Ge => a >= b,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::{Block, BlockKind, Function, Index, Pos, ValType};

    fn node(op: Op, line: usize) -> Node {
        Node::Instr(Instr {
            op,
            pos: Pos { line, column: 1 },
        })
    }

    fn folded(body: Vec<Node>) -> Vec<Node> {
        let mut module = Module {
            funcs: vec![Function {
                name: None,
                export: None,
                params: vec![],
                result: Some(ValType::F32),
                locals: vec![],
                body,
                pos: Pos::default(),
            }],
        };
        fold(&mut module);
        module.funcs.remove(0).body
    }

    #[test]
    fn arithmetic_bits_cover_rounding_and_extremes() {
        use FpBinOp::*;
        let cases = [
            (Mul, 0x3fc00000, 0x40100000, 0x40580000),
            (Sub, 0x40100000, 0x3fc00000, 0x3f400000),
            (Add, 0x3f800000, 0x33800000, 0x3f800000), // tie, even down
            (Add, 0x3f800001, 0x33800000, 0x3f800002), // tie, even up
            (Sub, 0x3f800000, 0x3f800000, 0),
            (Add, 0x80000000, 0x80000000, 0x80000000),
            (Add, 0x80000000, 0, 0),
            (Sub, 0x80000000, 0, 0x80000000),
            (Mul, 0x7f7fffff, 0x40000000, 0x7f800000),
            (Mul, 0xff7fffff, 0x40000000, 0xff800000),
            (Mul, 1, 0x3f000000, 0),
            (Mul, 0x80000001, 0x3f000000, 0x80000000),
            (Mul, 1, 0x3f000001, 1),
            (Add, 0x007fffff, 1, 0x00800000),
            (Div, 0x3f800000, 0x40400000, 0x3eaaaaab),
            (Div, 0x3f800000, 0x80000000, 0xff800000),
            (Div, 0, 0xc0000000, 0x80000000),
        ];
        for (op, a, b, expected) in cases {
            assert_eq!(
                folded(vec![
                    node(Op::F32Const(a), 1),
                    node(Op::F32Const(b), 2),
                    node(Op::F32Bin(op), 3)
                ]),
                vec![node(Op::F32Const(expected), 3)],
                "{op:?} {a:08x} {b:08x}"
            );
        }
    }

    #[test]
    fn arithmetic_nan_policy_is_explicit() {
        for op in [FpBinOp::Add, FpBinOp::Sub, FpBinOp::Mul, FpBinOp::Div] {
            for bits in [0x7fc00000, 0xffc12345, 0x7f800001, 0xff800001] {
                assert_eq!(binary(op, bits, 0x3f800000), CANONICAL_NAN);
                assert_eq!(binary(op, 0x3f800000, bits), CANONICAL_NAN);
            }
        }
        assert_eq!(binary(FpBinOp::Div, 0, 0), CANONICAL_NAN);
        assert_eq!(binary(FpBinOp::Sub, 0x7f800000, 0x7f800000), CANONICAL_NAN);
        assert_eq!(binary(FpBinOp::Mul, 0, 0x7f800000), CANONICAL_NAN);
    }

    #[test]
    fn sign_operations_preserve_nan_payloads_and_signed_zero() {
        for bits in [
            0, 0x80000000, 1, 0x80000001, 0x7f800000, 0xff800000, 0x7fc12345, 0xffc12345,
            0x7f800001, 0xff800001,
        ] {
            for (op, expected) in [
                (FpUnaryOp::Neg, bits ^ 0x80000000),
                (FpUnaryOp::Abs, bits & 0x7fffffff),
            ] {
                assert_eq!(
                    folded(vec![node(Op::F32Const(bits), 1), node(Op::F32Unary(op), 2)]),
                    vec![node(Op::F32Const(expected), 2)]
                );
            }
        }
    }

    #[test]
    fn comparisons_produce_i32_with_ieee_nan_and_zero_rules() {
        use CompareOp::*;
        for op in [Eq, Ne, Lt, Gt, Le, Ge] {
            for nan in [0x7fc00000, 0xffc12345, 0x7f800001] {
                for (a, b) in [(nan, 0x3f800000), (0x3f800000, nan)] {
                    assert_eq!(
                        folded(vec![
                            node(Op::F32Const(a), 1),
                            node(Op::F32Const(b), 2),
                            node(Op::F32Compare(op), 3)
                        ]),
                        vec![node(Op::I32Const(u32::from(op == Ne)), 3)]
                    );
                }
            }
            assert_eq!(
                compare(op, 0, 0x80000000),
                u32::from(matches!(op, Eq | Le | Ge))
            );
        }
    }

    #[test]
    fn nested_arithmetic_rounds_each_step_and_is_idempotent() {
        let body = vec![
            node(Op::F32Const(0x4b800000), 1),
            node(Op::F32Const(0x3f800000), 2),
            node(Op::F32Bin(FpBinOp::Add), 3),
            node(Op::F32Const(0x4b800000), 4),
            node(Op::F32Bin(FpBinOp::Sub), 5),
        ];
        let result = folded(body);
        assert_eq!(result, vec![node(Op::F32Const(0), 5)]);
        assert_eq!(folded(result.clone()), result);
    }

    #[test]
    fn dynamic_operation_and_side_effects_keep_their_positions() {
        let get = node(Op::LocalGet(Index::Number(0)), 11);
        let add = node(Op::F32Bin(FpBinOp::Add), 15);
        let result = folded(vec![
            get.clone(),
            node(Op::F32Const(0x3fc00000), 12),
            node(Op::F32Const(0x40100000), 13),
            node(Op::F32Bin(FpBinOp::Mul), 14),
            add.clone(),
        ]);
        assert_eq!(result, vec![get, node(Op::F32Const(0x40580000), 14), add]);
        for barrier in [
            Op::Nop,
            Op::Call(Index::Number(0)),
            Op::LocalTee(Index::Number(0)),
        ] {
            let body = vec![
                node(Op::F32Const(0x3f800000), 1),
                node(barrier, 2),
                node(Op::F32Const(0x40000000), 3),
                node(Op::F32Bin(FpBinOp::Add), 4),
            ];
            assert_eq!(folded(body.clone()), body);
        }
    }

    #[test]
    fn blocks_and_if_arms_fold_independently() {
        let expression = vec![
            node(Op::F32Const(0x3f800000), 2),
            node(Op::F32Const(0x40000000), 3),
            node(Op::F32Bin(FpBinOp::Add), 4),
        ];
        for kind in [BlockKind::Block, BlockKind::Loop, BlockKind::If] {
            let block = Block {
                kind,
                label: Some("kept".into()),
                result: Some(ValType::F32),
                body: expression.clone(),
                else_body: (kind == BlockKind::If).then(|| expression.clone()),
                pos: Pos { line: 1, column: 5 },
            };
            let result = folded(vec![Node::Block(block.clone())]);
            let Node::Block(actual) = &result[0] else {
                panic!("block removed")
            };
            assert_eq!(actual.kind, block.kind);
            assert_eq!(actual.label, block.label);
            assert_eq!(actual.result, block.result);
            assert_eq!(actual.pos, block.pos);
            assert_eq!(actual.body, vec![node(Op::F32Const(0x40400000), 4)]);
            assert_eq!(
                actual.else_body,
                block.else_body.map(|_| actual.body.clone())
            );
        }
    }

    #[test]
    fn fold_does_not_assume_values_across_a_block_or_of_another_type() {
        let barrier = Node::Block(Block {
            kind: BlockKind::Block,
            label: None,
            result: None,
            body: vec![],
            else_body: None,
            pos: Pos::default(),
        });
        let body = vec![
            node(Op::F32Const(0x3f800000), 1),
            barrier,
            node(Op::F32Const(0x40000000), 2),
            node(Op::F32Bin(FpBinOp::Add), 3),
        ];
        assert_eq!(folded(body.clone()), body);
        let body = vec![
            node(Op::I32Const(1), 1),
            node(Op::F32Unary(FpUnaryOp::Neg), 2),
        ];
        assert_eq!(folded(body.clone()), body);
    }
}
