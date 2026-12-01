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

Consulta el [reporte técnico](REPORTE.md) para el diseño y la evidencia y el [guion](DEMO.md) para reproducir la presentación.
