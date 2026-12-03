# Punto flotante sin hardware de punto flotante

**Pablo Andrés Dorado Suárez · Compiladores · Universidad Nacional de Colombia**

## Punto flotante en dispositivos IoT

Un nodo de Internet de las cosas (IoT) puede medir magnitudes continuas como la temperatura o el voltaje. Tras digitalizar la señal, el programa puede usar punto flotante para expresar la lectura en unidades físicas, calibrarla o filtrarla. Por ejemplo, el controlador del sensor interno de la ESP32-C6 entrega la temperatura en grados Celsius como un `float`. [Documentación del sensor](https://docs.espressif.com/projects/esp-idf/en/stable/esp32c6/api-reference/peripherals/temp_sensor.html)

La ESP32-C6 y la ESP32-C3 usan núcleos RISC-V RV32IMAC y RV32IMC, respectivamente. Ambos incluyen multiplicación y división enteras (`M`) y prescinden de las instrucciones de punto flotante (`F`). En diseños de bajo costo, omitir la unidad de punto flotante puede ahorrar área de hardware a cambio de realizar esos cálculos por software. [ESP32-C6](https://documentation.espressif.com/esp32-c6_datasheet_en.pdf#page=37) · [ESP32-C3](https://documentation.espressif.com/esp32-c3_datasheet_en.pdf#page=33) · [Tiny-FPU](https://cris.unibo.it/handle/11585/870181)

Elegimos **RV32IM** para reproducir esa restricción en Spike. Los 32 bits de un `f32` caben en un registro entero. Una multiplicación `f32.mul` de WebAssembly puede traducirse a una llamada a `__mulsf3`, que calcula el producto con instrucciones enteras.

Supongamos que un programa suma a una lectura `x` la corrección `1.5 × 2.25`. La suma debe esperar a que llegue la lectura. El compilador puede calcular el producto `3.375` de antemano y generar una sola llamada para la suma. Esta técnica se llama *plegado de constantes*.

Binaryen ya usa esta técnica para optimizar WebAssembly. Comprobamos que el pase `--precompute` de Binaryen 116 simplifica nuestra función `constants()` a `f32.const 3.875`. El proyecto integra el plegado antes de traducir las operaciones a llamadas a `libgcc` y sigue su efecto hasta el código de destino. Compilamos los mismos casos con y sin el pase para observar cuántas llamadas desaparecen del ensamblador RV32IM y si se conservan los bits del resultado.

## Diseño

`wat2rv` lee WAT, el formato textual de WebAssembly. Valida el programa antes de plegar, cuando los tipos ya se conocen y operaciones como `f32.mul` aún se pueden identificar. Luego hace el *lowering*, que convierte la pila y los bloques de WebAssembly en temporales y saltos.

| Fase | Entrada y salida | Decisión |
|---|---|---|
| Lectura de WAT | Texto → árbol con ubicaciones | El crate `wast` reconoce la sintaxis. El compilador normaliza las formas plana y parentizada y conserva solo las construcciones admitidas por el destino. |
| Verificación | Árbol → módulo con referencias resueltas | Se recogen las firmas de las funciones antes de verificar sus cuerpos. La pila de tipos permite comprobar operandos y resultados, incluidos los que atraviesan un salto. |
| Plegado opcional | Módulo validado → módulo simplificado | Las operaciones `f32` puras con operandos constantes se reemplazan por el literal correspondiente. |
| Lowering | Pila de operandos → IR con temporales | La IR mantiene las operaciones de punto flotante y separa su significado de la convención de llamadas de la máquina. |
| Emisión | IR → ensamblador RV32IM | El emisor asigna ranuras de pila a los temporales, genera prólogos y epílogos y selecciona las rutinas `libgcc`. |

En RV32IM, `f32.mul` se implementa con una llamada a `__mulsf3`. Los patrones binarios de los operandos viajan en `a0` y `a1`, y el resultado vuelve en `a0`. Los temporales se conservan en memoria entre llamadas y el marco se alinea a 16 bytes. Para `f32.neg` y `f32.abs` basta con modificar el bit de signo. Las comparaciones traducen el entero de retorno de `libgcc` al `i32` booleano de WebAssembly. El resumen inscrito describía una biblioteca escrita desde cero. La solución final utiliza las rutinas de `libgcc`, y el aporte del proyecto abarca el compilador que las selecciona y la optimización que permite eliminar algunas llamadas.

## Cómo se pliega una expresión

`f32.const` pone un número en la pila. Las instrucciones `f32.const 1.5`, `f32.const 2.25` y `f32.mul` dejan el mismo producto que una sola instrucción `f32.const 3.375`.

El pase recorre cada bloque. Cuando encuentra una operación que admite plegado, busca justo antes las instrucciones que cargan los literales que necesita. Si están allí, cambia esas instrucciones y la operación por el resultado. En `constants()`, el producto `3.375` se usa para plegar la suma con `0.5`. En `partial(x)` queda la suma porque depende de `x`. Cada rama de un `if` se recorre por separado.

Cada operación conserva el orden de sus operandos y el tipo del resultado. Por ejemplo, el resultado de una comparación `f32.lt` se representa con `i32.const 0` o `i32.const 1`.

**Redondeo.** La suma de `16 777 216 + 1` cae entre dos números que sí se pueden representar en `f32`. La regla de redondeo de WebAssembly elige `16 777 216`. Por eso `(16 777 216 + 1) − 16 777 216` da cero si se redondea después de cada operación. Si se conserva el `1` con mayor precisión hasta hacer la resta, da uno.

**Resultados especiales.** `0.0 / 0.0` devuelve NaN (*not a number*). Algunos resultados NaN admiten varios patrones de bits en WebAssembly. Como las pruebas comparan los 32 bits, el pase usa `0x7fc00000` para los NaN producidos por aritmética. Es el patrón observado en la versión de `libgcc` usada en la evaluación. `neg` y `abs` solo actúan sobre el bit de signo y conservan los demás bits.

## Pruebas y mediciones

Las pruebas del plegado compilan cada entrada con y sin el pase. Comparan los 32 bits que devuelven ambas versiones con los patrones esperados y, en 176 casos, con una llamada directa a `libgcc`. La suite de regresión compara funciones compiladas por Rust y Python con los mismos argumentos en Spike. Para medir qué código eliminó el pase, contamos las instrucciones `call` a `libgcc` en el ensamblador.

| Verificación | Resultado |
|---|---:|
| Pruebas de Cargo | 38 aprobadas |
| Comparaciones Rust–Python en Spike | 1.039 coincidencias exactas |
| Casos con y sin plegado en Spike | 212 pares, cero diferencias de bits |
| Comparaciones numéricas con llamadas directas a `libgcc` | 176 coincidencias exactas |
| Llamadas a `libgcc` en el ensamblador | 197 sin plegado, 6 con plegado |

En la demostración, `constants()` devuelve `0x40780000` en las dos variantes. En una ejecución el contador pasó de 168 a 20 y desaparecieron las llamadas a `__mulsf3` y `__addsf3`. Para `partial(2.0)`, el resultado fue `0x40ac0000` en ambos modos, la multiplicación se plegó y la suma quedó en ejecución. En esa prueba el contador pasó de 153 a 66.

Las pruebas se ejecutaron con Rust 1.98.0, xPack GCC 15.2.0 para `rv32im/ilp32` y Spike 1.1.1-dev. El verificador revisa las palabras desensambladas del ELF enlazado y rechaza opcodes de punto flotante. `instret` es la diferencia de instrucciones retiradas alrededor de la llamada. Incluye el puente C y las instrucciones del entorno simulado ejecutadas durante ese intervalo. Los conteos describen las ejecuciones indicadas y pueden variar entre casos o con cambios en el entorno.

## Limitaciones y trabajo futuro

El módulo de entrada se limita a un subconjunto escalar de WAT. Las funciones pueden retornar hasta un valor, las llamadas son directas y el emisor admite hasta ocho argumentos. Quedan como trabajo futuro la asignación de registros, la compatibilidad con memoria WebAssembly, `f64` y las conversiones numéricas. Las pruebas se ejecutaron en Spike. Medir tiempo y energía en un nodo IoT requiere ejecutar y medir una aplicación en el dispositivo.

## Contribución y herramientas

Pablo Andrés Dorado Suárez es el único integrante y es responsable de las decisiones de diseño y de la entrega. La investigación preliminar usó Claude Opus 5.5 y Consensus para explorar literatura y preparar el plan. OpenAI Codex asistió en la revisión del prototipo, el port a Rust, la preparación de pruebas y la redacción técnica. Las referencias siguientes identifican las fuentes técnicas de las afirmaciones del reporte.

- WebAssembly Community Group, [WebAssembly Core Specification](https://webassembly.github.io/spec/core/) y [semántica numérica](https://webassembly.github.io/spec/core/exec/numerics.html).
- WebAssembly Community Group, [pase `Precompute` de Binaryen 116](https://github.com/WebAssembly/binaryen/blob/version_116/src/passes/Precompute.cpp).
- Bytecode Alliance, [`wast` y `wasm-tools`](https://github.com/bytecodealliance/wasm-tools).
- RISC-V International, [nomenclatura de instrucciones base y extensiones](https://docs.riscv.org/reference/isa/unpriv/naming.html) y [RISC-V ABIs Specification](https://riscv-non-isa.github.io/riscv-elf-psabi-doc/).
- GCC, [Soft float library routines](https://gcc.gnu.org/onlinedocs/gccint/Soft-float-library-routines.html).
- Rust Project, [operaciones y representación de `f32`](https://doc.rust-lang.org/std/primitive.f32.html).
- RISC-V Software, [Spike](https://github.com/riscv-software-src/riscv-isa-sim) y [Proxy Kernel](https://github.com/riscv-software-src/riscv-pk).
