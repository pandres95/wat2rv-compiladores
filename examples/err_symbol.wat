;; Symbol error: $y is not declared (line 5).
(module
  (func $bad (export "bad") (param $x f32) (result f32)
    local.get $x
    local.get $y
    f32.add))
