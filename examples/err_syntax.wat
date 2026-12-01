;; Syntax error: the ')' after 'f32' in the param is missing (line 3).
(module
  (func $area (export "area") (param $r f32 (result f32)
    local.get $r
    local.get $r
    f32.mul
    f32.const 3.14159
    f32.mul))
