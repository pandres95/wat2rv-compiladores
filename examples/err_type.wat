;; Type error: f32.add is given an i32 (line 6).
(module
  (func $bad (export "bad") (param $n i32) (param $x f32) (result f32)
    local.get $x
    local.get $n
    f32.add))
