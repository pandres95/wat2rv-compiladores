;; Squared distance between two points: (x1-x2)^2 + (y1-y2)^2.
;; Uses a helper function and a call.
(module
  (func $sq (param $a f32) (result f32)
    local.get $a
    local.get $a
    f32.mul)

  (func $dist2 (export "dist2") (param $x1 f32) (param $y1 f32) (param $x2 f32) (param $y2 f32) (result f32)
    local.get $x1
    local.get $x2
    f32.sub
    call $sq
    local.get $y1
    local.get $y2
    f32.sub
    call $sq
    f32.add))
