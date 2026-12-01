;; Run each export with --no-fold and --fold, then compare raw result bits.
;; constants() -> 0x40780000 (3.875), two libgcc calls become zero.
;; partial(0x40000000) -> 0x40ac0000 (5.375), two calls become one.
;; choose(1) -> 0x40580000; choose(0) -> 0x3f400000.
;; choose keeps its dynamic condition and folds each arm independently.
(module
  (func (export "constants") (result f32)
    (f32.add
      (f32.mul (f32.const 1.5) (f32.const 2.25))
      (f32.const 0.5)))
  (func (export "partial") (param $x f32) (result f32)
    (f32.add (local.get $x)
      (f32.mul (f32.const 1.5) (f32.const 2.25))))
  (func (export "choose") (param $flag i32) (result f32)
    local.get $flag
    if (result f32)
      f32.const 1.5
      f32.const 2.25
      f32.mul
    else
      f32.const 2.25
      f32.const 1.5
      f32.sub
    end))
