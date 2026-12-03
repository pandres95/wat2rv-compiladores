# Guía de estudio y guion de la demostración

Lee el código siguiendo una sola instrucción. En `area.wat`, los dos `local.get $r` ponen el mismo parámetro en la pila, y el primer `f32.mul` produce un único resultado. Sigue esa multiplicación hasta que aparezca como `call __mulsf3`. Después repite el recorrido con `folding.wat` para ver por qué allí desaparece la llamada.

## Cómo está organizada la carpeta

| Parte | Archivos | Qué conviene entender |
|---|---|---|
| Entrada y coordinación | [`Cargo.toml`](Cargo.toml), [`src/main.rs`](src/main.rs), [`src/lib.rs`](src/lib.rs) | Dependencia `wast`, opciones de la CLI y orden de las fases. La función `compile` contiene el recorrido completo. |
| Modelos del compilador | [`src/model.rs`](src/model.rs), `IrOp` al inicio de [`src/backend.rs`](src/backend.rs#L13) | `Module → Function → Node`. Un `Node` es una instrucción o un bloque. La IR representa temporales y etiquetas explícitos y todavía distingue operaciones `f32`. |
| Frontend y verificación | [`src/frontend.rs`](src/frontend.rs) | `wast` reconoce WAT. El código del proyecto adapta el árbol, comprueba el subconjunto, resuelve símbolos e índices y verifica tipos y saltos. |
| Plegado | [`src/fold.rs`](src/fold.rs#L31) | Sustituye una operación `f32` y los productores literales contiguos de sus operandos por una constante. Esta es la extensión evaluada. |
| Lowering y emisión | [`src/backend.rs`](src/backend.rs) | El lowering traduce la pila a temporales y el control a saltos. El emisor usa la ABI entera, ranuras de pila y rutinas de `libgcc`. |
| Ejecución y evidencia | [`run.sh`](run.sh), [`Dockerfile`](Dockerfile), [`runtime/main.c`](runtime/main.c), [`tests/`](tests/) | Ensamblan y ejecutan el resultado, comprueban el ELF y comparan bits, llamadas e instrucciones retiradas. |
| Prototipo de referencia | [`wat2rv/`](wat2rv/) | Implementación previa en Python, utilizada por `tests/parity.py` para comparar resultados contra Rust. |

## Orden de lectura para la sustentación

1. **Entrada y tipos.** Abre [`compile`](src/lib.rs#L23), [`parse`](src/frontend.rs#L101) y [`validate`](src/frontend.rs#L512). Ubica la firma de la función y cómo `$r` se vuelve el índice `0`. En el primer `f32.mul`, explica la transición `[f32, f32] → [f32]`. Contrástala con `examples/err_type.wat`, donde `f32.add` recibe un `i32` en lugar de un `f32`.
2. **Dos pilas distintas.** En [`Lowerer::instr`](src/backend.rs#L187), los elementos de la pila ya son IDs de temporales. El primer `f32.mul` toma dos IDs y produce `t2 = f32.mul t0, t1`. En [`Emitter::instr`](src/backend.rs#L832), busca `__mulsf3`. Las palabras de los operandos se cargan en `a0` y `a1`. El retorno se guarda desde `a0` en la ranura de `t2`.
3. **Control.** Lee [`average.wat`](examples/average.wat), [`branch`](src/backend.rs#L287) y [`block`](src/backend.rs#L397). El `br_if $done` sale al final del bloque al cumplirse la condición. El `br $next` vuelve al inicio del bucle. Si el destino del `br_if` recibe un resultado, el valor sigue en la pila del camino que continúa.
4. **Plegado.** Lee [`fold_body`](src/fold.rs#L31) y [`binary`](src/fold.rs#L98). Traza los reemplazos `(1.5, 2.25, mul) → 3.375` y `(3.375, 0.5, add) → 3.875`. Luego explica por qué `x + (1.5 × 2.25)` conserva la suma. Para justificar el redondeo por paso, usa el resultado cero de `(16777216 + 1) − 16777216` en `f32`.
5. **Evidencia.** En [`tests/folding.py`](tests/folding.py#L290), identifica las comparaciones de bits, los resultados de referencia y el conteo estático de llamadas esperadas. En [`runtime/main.c`](runtime/main.c#L61), ubica las dos lecturas de `instret`. Esa diferencia mide instrucciones retiradas alrededor de la llamada simulada, incluido el puente C. El conteo de llamadas proviene del ensamblador.

## Guion de grabación

El enunciado fija un máximo de cinco minutos para el video. El guion apunta a **4:30**. Graba la pantalla con tu narración desde la raíz del repositorio. Construye la imagen de Docker y ejecuta `cargo build --locked --target-dir target` antes de empezar para que se vea el programa en funcionamiento desde la primera toma.

| Tiempo | Qué mostrar | Qué explicar |
|---|---|---|
| 0:00–0:25 | Título y problema | El SDK de la ESP32-C6 entrega la temperatura interna como `float`. Su núcleo carece de la extensión `F`. `wat2rv` traduce WAT a RV32IM y la demostración se ejecuta en Spike. |
| 0:25–1:40 | `area.wat`, tokens, árbol, símbolos, pila de tipos, IR y ensamblador | Sigue el primer `f32.mul`. `$r` se resuelve al índice `0`, la operación consume dos `f32` y deja uno, y el emisor genera `call __mulsf3`. |
| 1:40–2:15 | `area` y `average` en Spike | Muestra las entradas y salidas. Con radio `2.0`, `area` devuelve aproximadamente `12.56636`. En `average`, el bucle produce `1.5` para `n = 4`. |
| 2:15–2:40 | `err_type.wat` y `err_symbol.wat` | Muestra la ubicación y el motivo de cada error. Una suma recibe un `i32` donde espera un `f32` y otro ejemplo usa un local no declarado. |
| 2:40–4:05 | `constants()` con y sin `--fold` | Ejecuta ambos modos. El resultado es `0x40780000` en los dos. El ensamblador pasa de dos llamadas a `libgcc` a una carga de la constante y `instret` baja de 168 a 20. Si hay tiempo, muestra que `partial(2.0)` todavía necesita la suma. |
| 4:05–4:30 | Resultado y créditos | Los 212 pares de la prueba devolvieron los mismos bits. Muestra el enlace al reporte y acredita las fuentes que usaste, incluido el prototipo Python propio como referencia de regresión. |

```sh
mkdir -p build
target/debug/wat2rv examples/area.wat --dump tokens,tree,symbols,ir -o build/area-demo.s
rg 'call __mulsf3' build/area-demo.s
./run.sh examples/area.wat area 40000000
./run.sh examples/average.wat average 4
target/debug/wat2rv examples/err_type.wat
target/debug/wat2rv examples/err_symbol.wat
./run.sh --no-fold examples/folding.wat constants
./run.sh --fold examples/folding.wat constants
for asm in build/folding.no-fold.s build/folding.fold.s; do
  printf '\n%s\n' "$asm"
  sed -n '/^\.Lwat_fn0:/,/^\.Lwat_fn0_ret:/p' "$asm" | rg 'call |li .*0x40780000'
done
```

Para ver el árbol optimizado sin ejecutar Spike:

```sh
target/debug/wat2rv examples/folding.wat --fold --dump tree,ir
```

En el cierre, describe `instret` como instrucciones retiradas durante la llamada en Spike, incluido el puente C. La comparación mide el efecto de aplicar el plegado antes de traducir las operaciones `f32` a llamadas a `libgcc`. El [reporte](REPORTE.pdf) documenta los resultados y las fuentes para los créditos, entre ellas la especificación de WebAssembly, `wast`, la ABI RISC-V, `libgcc`, Spike y Binaryen.

Preguntas de sustentación para preparar antes de grabar:

- ¿Qué valida la pila de tipos y qué representa la pila de temporales?
- ¿Por qué `br_if` conserva los valores en la ruta donde el salto no se toma?
- ¿Cómo pasan argumentos y retornos `f32` en `ilp32`?
- ¿Qué cambia al activar `--fold` y cómo verificamos el redondeo intermedio?
- ¿Qué mide `instret` y cómo delimitamos el alcance de la comparación?
