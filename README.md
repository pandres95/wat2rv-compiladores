# wat2rv

Compilador en Rust de un subconjunto de WebAssembly Text (WAT) a ensamblador RISC-V de 32 bits. El destino es **RV32IM con ABI `ilp32`**. Las operaciones `f32` se traducen a operaciones enteras o llamadas a `libgcc`. Un pase opcional pliega las expresiones de punto flotante que tienen operandos constantes.

## Compilar y ver las fases

Con Rust 1.88 o superior, desde la raíz de este repositorio:

```sh
cargo build --locked --target-dir target
cargo test --locked --target-dir target
target/debug/wat2rv examples/area.wat --dump tokens,tree,symbols,ir,asm -o area.s
```

Sin `-o` ni `--dump`, el ensamblador se escribe en la salida estándar. `--fold` activa la optimización. `--no-fold` selecciona el modo predeterminado. Los diagnósticos incluyen archivo, línea, columna y fase. Un error devuelve código distinto de cero.

## Organización del repositorio

| Ruta | Qué encontrarás |
|---|---|
| [`src/`](src/) | El compilador en Rust, desde la lectura de WAT hasta la emisión de ensamblador RV32IM. |
| [`examples/`](examples/) | Entradas WAT para probar el compilador. `area.wat` muestra el cálculo en punto flotante, `average.wat` incluye un bucle y `folding.wat` permite comparar el código con y sin plegado. Los archivos `err_*.wat` muestran los diagnósticos. |
| [`tests/`](tests/) | Pruebas de regresión frente al prototipo Python, comparación de resultados con y sin plegado y verificación del ejecutable RISC-V. Las pruebas unitarias de Rust están junto al código en `src/`. |
| [`runtime/`](runtime/) | El programa C que invoca una función compilada en Spike. Recibe sus argumentos y muestra los bits del resultado y el contador `instret`. |
| [`Dockerfile`](Dockerfile) y [`run.sh`](run.sh) | El Dockerfile prepara la cadena de herramientas. `run.sh` compila un ejemplo WAT, ensambla y enlaza el resultado, lo verifica y lo ejecuta en Spike. |
| [`wat2rv/`](wat2rv/) | El prototipo en Python que se usa como referencia en las pruebas de regresión del compilador Rust. |
| [`Cargo.toml`](Cargo.toml) y [`Cargo.lock`](Cargo.lock) | El manifiesto del proyecto Rust y las versiones exactas de sus dependencias. |
| [`REPORTE.pdf`](REPORTE.pdf), [`REPORTE.tex`](REPORTE.tex) y [`REPORTE.md`](REPORTE.md) | El reporte técnico, su fuente LaTeX y la versión en Markdown. Cubren la motivación, el diseño, la extensión y su evaluación. |
| [`DEMO.md`](DEMO.md) | Guía para estudiar el código paso a paso y reproducir los ejemplos del video. |

`target/` y `build/` se generan al compilar y ejecutar los ejemplos. Los archivos de ensamblador y los ejecutables RISC-V que produce `run.sh` quedan en `build/`.

### Código del compilador (`src/`)

Para seguir una entrada WAT hasta el ensamblador, empieza en [`compile`](src/lib.rs#L23). Ahí se ve el orden de las fases y dónde se aplica el plegado.

| Archivo | Qué hace |
|---|---|
| [`main.rs`](src/main.rs) | Interfaz de línea de comandos. Lee el archivo WAT, interpreta opciones como `--fold` y `--dump`, llama a `compile` y presenta el resultado o el diagnóstico. |
| [`lib.rs`](src/lib.rs) | Expone `compile`, que recibe el texto WAT y encadena las fases desde el análisis y la validación hasta la emisión del ensamblador. También recoge las vistas intermedias solicitadas con `--dump`. |
| [`model.rs`](src/model.rs) | Define los datos que comparten las fases. Incluye el árbol de módulos, funciones y bloques, las instrucciones, los tipos de valores y los diagnósticos con su ubicación. |
| [`frontend.rs`](src/frontend.rs) | Lee tokens y sintaxis de WAT mediante `wast` y los adapta al árbol del proyecto. Resuelve nombres a índices y comprueba los tipos de la pila, los resultados de los bloques y los saltos. |
| [`fold.rs`](src/fold.rs) | Implementa el plegado de constantes. En el árbol validado, reemplaza operaciones con operandos `f32.const` contiguos por el resultado calculado al compilar. |
| [`backend.rs`](src/backend.rs) | Define la representación intermedia (IR). Traduce la pila de operandos a temporales y el control estructurado a etiquetas y saltos. Luego emite ensamblador RV32IM y selecciona las llamadas a `libgcc` que requiere el cálculo de punto flotante. |

## Ensamblar y ejecutar en Spike

```sh
docker build -t wat2rv-toolchain:local .
./run.sh examples/area.wat area 40000000
./run.sh examples/average.wat average 4
```

El Dockerfile instala Rust, xPack GCC 15.2.0 y revisiones fijadas de Spike y `pk`. El primer `docker build` descarga la cadena y compila Spike. `run.sh` acepta los argumentos como patrones hexadecimales de 32 bits. Por ejemplo, `40000000` representa `2.0` como `f32` y `4` es el entero `4`. Ensambla con `-march=rv32im -mabi=ilp32`, verifica los opcodes del ejecutable y lo ejecuta en Spike.

El programa de prueba en C imprime `result`, que contiene los bits de retorno, e `instret`, la diferencia de instrucciones retiradas alrededor de la llamada. La medición abarca el puente C, la función y las rutinas que invoque. El ensamblador y el ELF de cada variante quedan separados en `build/`.

La suite diferencial usa el prototipo Python como referencia de regresión. Las pruebas de la extensión también contienen resultados esperados con bits fijados de manera independiente.

```sh
docker run --rm -v "$PWD:/work" -w /work wat2rv-toolchain:local sh -ec '
  export CARGO_TARGET_DIR=/work/build/cargo-docker
  cargo test --locked
  cargo build --locked
  python3 tests/parity.py --compiler "$CARGO_TARGET_DIR/debug/wat2rv"
  python3 tests/folding.py --compiler "$CARGO_TARGET_DIR/debug/wat2rv"
'
```

## Alcance

Módulos con funciones definidas en el mismo archivo. Se admiten `i32`, `f32`, locales, llamadas directas y control estructurado con `if`, `block`, `loop`, `br`, `br_if` y `return`. Se admite hasta un resultado y un export por función y hasta ocho parámetros enteros o flotantes de 32 bits. El backend utiliza ranuras de pila para locales y temporales.

## Recompilar el reporte

Con TeX Live disponible, ejecuta este comando desde la raíz del repositorio.

```sh
latexmk -pdf -outdir=build/report REPORTE.tex
```
