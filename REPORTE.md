# Punto flotante sin hardware de punto flotante

**Pablo Andrés Dorado Suárez · Compiladores · Universidad Nacional de Colombia**

## Problema

Un módulo WebAssembly puede utilizar operaciones `f32` aunque el procesador de destino carezca de instrucciones de punto flotante. El proyecto implementa un compilador para un subconjunto del formato textual WAT. Recibe un módulo, comprueba que esté bien formado y genera ensamblador RV32IM que conserva las representaciones de los valores `f32` como palabras de 32 bits. El producto es un ejecutable verificable en Spike.

## Diseño

| Fase | Entrada y salida | Decisión |
|---|---|---|
| Lectura de WAT | Texto → árbol con ubicaciones | El crate `wast` reconoce la sintaxis. El compilador normaliza las formas plana y parentizada y conserva solo las construcciones admitidas por el destino. |
| Verificación | Árbol → módulo con referencias resueltas | Se recogen las firmas de las funciones antes de verificar sus cuerpos. La pila de tipos permite comprobar operandos y resultados, incluidos los que atraviesan un salto. |
| Plegado opcional | Módulo validado → módulo simplificado | Las operaciones `f32` puras con operandos constantes se reemplazan por el literal correspondiente. |
| Lowering | Pila de operandos → IR con temporales | La IR mantiene las operaciones de punto flotante y separa su significado de la convención de llamadas de la máquina. |
| Emisión | IR → ensamblador RV32IM | El emisor asigna ranuras de pila a los temporales, genera prólogos y epílogos y selecciona las rutinas `libgcc`. |

En RV32IM, `f32.mul` se implementa con una llamada a `__mulsf3`. Los patrones binarios de los operandos viajan en `a0` y `a1`, y el resultado vuelve en `a0`. Los temporales se conservan en memoria entre llamadas y el marco se alinea a 16 bytes. Para `f32.neg` y `f32.abs` basta con modificar el bit de signo. Las comparaciones traducen el entero de retorno de `libgcc` al `i32` booleano de WebAssembly. El resumen inscrito describía una biblioteca escrita desde cero. La solución final utiliza las rutinas de `libgcc`, y el aporte del proyecto abarca el compilador que las selecciona y la optimización que permite eliminar algunas llamadas.

## Plegado de constantes

Después de validar, el pase recorre las instrucciones en orden de ejecución y reemplaza un operador puro cuando sus operandos ya están representados por literales contiguos. Procesa cada brazo o cuerpo anidado por separado. Una operación que depende de un parámetro permanece en el programa. Se guarda un resultado binary32 tras cada operación para preservar el redondeo de una cadena de cálculo. `neg` y `abs` conservan la carga de un NaN y modifican su signo mediante máscaras. Los NaN producidos por aritmética se ajustan al patrón observado en la versión de `libgcc` usada para la evaluación.

## Pruebas y mediciones

La suite diferencial compila funciones equivalentes por las rutas Rust y Python. Después las enlaza y ejecuta con los mismos argumentos en Spike y compara los 32 bits del retorno. Las pruebas del plegado compilan cada entrada dos veces, verifican los patrones en ambas ejecuciones y comprueban qué llamadas permanecen en el ensamblador.

| Verificación | Resultado |
|---|---:|
| Pruebas de Cargo | 38 aprobadas |
| Comparaciones Rust–Python en Spike | 1.039 coincidencias exactas |
| Casos con y sin plegado en Spike | 212 pares, cero diferencias de bits |
| Comparaciones numéricas con llamadas directas a `libgcc` | 176 coincidencias exactas |
| Llamadas emitidas en la colección de plegado | 197 → 6 |

En la demostración, `constants()` devuelve `0x40780000` en las dos variantes. En una ejecución el contador pasó de 168 a 20 y desaparecieron las llamadas a `__mulsf3` y `__addsf3`. Para `partial(2.0)`, el resultado fue `0x40ac0000` en ambos modos, la multiplicación se plegó y la suma quedó en ejecución. En esa prueba el contador pasó de 153 a 66.

Las pruebas se ejecutaron con Rust 1.98.0, xPack GCC 15.2.0 para `rv32im/ilp32` y Spike 1.1.1-dev. El verificador revisa las palabras desensambladas del ELF enlazado y rechaza opcodes de punto flotante. `instret` es la diferencia de instrucciones retiradas alrededor de la llamada. Incluye el puente C y las instrucciones del entorno simulado ejecutadas durante ese intervalo. Los conteos describen las ejecuciones indicadas y pueden variar entre casos o con cambios en el entorno.

## Limitaciones y trabajo futuro

El módulo de entrada se limita a un subconjunto escalar de WAT. Las funciones pueden retornar hasta un valor, las llamadas son directas y el emisor admite hasta ocho argumentos. Quedan como trabajo futuro la asignación de registros, la compatibilidad con memoria WebAssembly, `f64` y las conversiones numéricas. Las pruebas diferenciales fundamentan las afirmaciones sobre los programas y las herramientas probados.

## Contribución y herramientas

Pablo Andrés Dorado Suárez es el único integrante y es responsable de las decisiones de diseño y de la entrega. La investigación preliminar usó Claude Opus 5.5 y Consensus para explorar literatura y preparar el plan. OpenAI Codex asistió en la revisión del prototipo, el port a Rust, la preparación de pruebas y la redacción técnica. Las referencias siguientes identifican las fuentes técnicas de las afirmaciones del reporte.

- WebAssembly Community Group, [WebAssembly Core Specification](https://webassembly.github.io/spec/core/) y [semántica numérica](https://webassembly.github.io/spec/core/exec/numerics.html).
- Bytecode Alliance, [`wast` y `wasm-tools`](https://github.com/bytecodealliance/wasm-tools).
- RISC-V International, [RISC-V ABIs Specification](https://riscv-non-isa.github.io/riscv-elf-psabi-doc/).
- GCC, [Soft float library routines](https://gcc.gnu.org/onlinedocs/gccint/Soft-float-library-routines.html).
- Rust Project, [operaciones y representación de `f32`](https://doc.rust-lang.org/std/primitive.f32.html).
- RISC-V Software, [Spike](https://github.com/riscv-software-src/riscv-isa-sim) y [Proxy Kernel](https://github.com/riscv-software-src/riscv-pk).
