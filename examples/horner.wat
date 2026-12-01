;; Polynomial 2x^3 - 6x^2 + 2x - 1 by Horner's rule, written folded:
;; ((2x - 6)x + 2)x - 1
(module
  (func $horner (export "horner") (param $x f32) (result f32)
    (f32.sub
      (f32.mul
        (f32.add
          (f32.mul
            (f32.sub (f32.mul (f32.const 2.0) (local.get $x)) (f32.const 6.0))
            (local.get $x))
          (f32.const 2.0))
        (local.get $x))
      (f32.const 1.0))))
