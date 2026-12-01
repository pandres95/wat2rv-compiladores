# Guion de la demostración

Grabar desde la raíz del repositorio, con la imagen construida y `cargo build --locked --target-dir target` ya completado. Mostrar las ventanas de terminal y el código con un tamaño de letra legible. La duración objetivo es 4:30.

| Tiempo | Qué mostrar | Qué explicar |
|---|---|---|
| 0:00–0:30 | `examples/area.wat` | La entrada es WAT y el destino tiene instrucciones enteras. Un `f32` viaja como 32 bits en un registro entero. |
| 0:30–1:55 | Vistas de tokens, árbol, símbolos, pila de tipos e IR del ejemplo de área | `wast` lee el texto. El verificador resuelve `$r` e intercambia tipos en la pila. El lowering materializa temporales y el emisor traduce `f32.mul` a `__mulsf3`. |
| 1:55–2:35 | Ejecución de área y promedio en Spike | El promedio añade un `loop` y un salto condicional. Señalar los bits y el contador `instret`. |
| 2:35–3:00 | `err_type.wat` | Mostrar el diagnóstico con la ubicación y los tipos de los operandos. |
| 3:00–4:30 | Caso constante con y sin `--fold` | Contrastar el ensamblador, los bits y el contador. Mostrar también un caso parcialmente constante si queda tiempo. |

```sh
target/debug/wat2rv examples/area.wat --dump tokens,tree,symbols,ir -o area.s
rg 'call __mulsf3' area.s
./run.sh examples/area.wat area 40000000
./run.sh examples/average.wat average 4
target/debug/wat2rv examples/err_type.wat
./run.sh --no-fold examples/folding.wat constants
./run.sh --fold examples/folding.wat constants
./run.sh --no-fold examples/folding.wat partial 40000000
./run.sh --fold examples/folding.wat partial 40000000
```

Preguntas de sustentación para preparar antes de grabar:

- ¿Qué valida la pila de tipos y qué representa la pila de temporales?
- ¿Por qué `br_if` conserva los valores en la ruta donde el salto no se toma?
- ¿Cómo pasan argumentos y retornos `f32` en `ilp32`?
- ¿Qué cambia al activar `--fold` y cómo verificamos el redondeo intermedio?
- ¿Qué mide `instret` y cómo delimitamos el alcance de la comparación?
