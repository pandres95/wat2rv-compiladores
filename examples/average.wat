;; Average of the integers 1..n, as f32, using a loop.
;; Mixes the flat and the folded forms.
(module
  (func $average (export "average") (param $n i32) (result f32)
    (local $i i32)
    (local $sum f32)
    (local.set $i (i32.const 1))
    (block $done
      (loop $next
        ;; leave when i > n, that is, when n < i
        (br_if $done (i32.lt_s (local.get $n) (local.get $i)))
        (local.set $sum
          (f32.add (local.get $sum) (f32.const 1.5)))
        (local.set $i (i32.add (local.get $i) (i32.const 1)))
        (br $next)))
    local.get $sum
    f32.const 4.0
    f32.div))
