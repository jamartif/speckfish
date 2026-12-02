# Plan de mejora de speckfish

Objetivo: una CLI que junte Spec Kit y Elephant-Goldfish Model (EGM) y haga más, en menos pasos.

Estado de partida: 151 tests en verde (`pytest tests`), Claude y Copilot verificados de principio a fin. El problema principal es que el usuario sigue encadenando a mano 6–9 comandos, y los batches (`--all-features`) tienen errores que ni los tests ni la CI detectan.

> Nota: `pytest` sin argumentos recoge también `TokenEconomizer/` (carpeta sin trackear) y da 43 fallos ajenos al proyecto. Con `pytest tests` pasan los 151.

## Fase 0 — Errores que corregir ya

**Estado: hecha y en `main`.** Los 13 errores y la higiene siguiente tienen regresiones en
`tests/test_phase0.py`; la suite completa, Ruff y la CI están en verde.

Hallazgo adicional: el `speckfish` instalado en editable apuntaba a otra copia (`C:\Users\javie\dev\sdd-lab\speckfish`), así que `pytest` probaba esa y no este repo. Corregido con `pythonpath = ["src"]`.

| # | Error | Dónde | Efecto |
|---|---|---|---|
| 1 | En los batches el nombre del paso lleva la feature (`review-001-x`), y `postprocess` busca `step == "review"` exacto | `runner.py:343`, `steps.py:365` | `review --all-features` nunca lee los blockers: **sale con 0 aunque haya blockers**. El gate de CI no sirve para batches. Igual con `drift-*` y `specify-N`, que tampoco se validan |
| 2 | `do_drift` siempre escribe en `artifacts/drift`, pero `run_step` lo busca en `artifacts/drift-<feature>` | `steps.py:788` | Los drifts de cada feature se pisan entre sí y `--skip-existing` no encuentra el informe |
| 3 | `execute` nombra el log con `step` y no con `label` | `runner.py:86` | En batches de `plan`/`tasks` hay un único `plan.log` sobrescrito, y `res.log` apunta a un fichero que no existe |
| 4 | `specify --split --review` usa siempre el nombre de paso `review` | `steps.py:733` | Cada revisión sobrescribe la anterior en la misma run |
| 5 | Con copilot o codex, `do_specify` y `do_plan` no expanden `@fichero` ni añaden el idioma; además hay una rama muerta con `h.name == "claude"` repetido | `steps.py:476-482`, `515` | `specify @req.md --harness copilot` pasa el texto literal `@req.md` al agente |
| 6 | `_specify_each` usa el slash command de Claude para cualquier harness y no añade el idioma | `steps.py:720` | Con `--split` y codex/copilot los prompts no son los correctos |
| 7 | Al cerrar un agente por inactividad, el resultado solo se da por bueno si hay informes | `runner.py:477` | `specify`, `plan` o `implement` que sí terminaron se marcan como fallidos |
| 8 | `_git_dirty` solo mira el estado al final | `runner.py:299` | En un repo que ya tenía cambios, `implement` "pasa" aunque no escriba nada. Hay que comparar antes y después |
| 9 | Error tipográfico `r"C:\Program Files\Gitin\git.exe"` | `config.py:195` | La ruta de reserva de git en Windows no funciona |
| 10 | `skill_prompt_for` manda leer `docs/copilot.md` "del proyecto Spec Kit", que no existe | `prompts.py:358` | Debe apuntar a `.github/skills/speckit-*/SKILL.md` o `.agents/skills/...` |
| 11 | Opciones ignoradas sin aviso: `review --with-analyze` sin target y `plan --with-clarify --all-features` | `cli.py:566`, `610` | El usuario cree que se ejecutó algo que no se ejecutó |
| 12 | `review` y `drift` sin target usan la feature más reciente por mtime; `plan` y `tasks` usan `.specify/feature.json` | `steps.py:532`, `784` | Se puede revisar una feature distinta de la planificada |
| 13 | Los fallos de cuota/auth se detectan buscando `"429"` y `"credit"` en cualquier salida | `runner.py:216` | Falsos positivos que acaban en exit 3 |

Higiene:

- [x] `testpaths = ["tests"]` en `pyproject.toml`.
- [x] `ruff` está en las dependencias de desarrollo y lo ejecutan la CI de tests y la de PR.
- [x] La firma de `execute` declara los seis valores que devuelve.
- [x] Hay un test de regresión por cada fila de la tabla.

**Causa común de 1–4:** la misma cadena se usa como tipo de paso y como etiqueta del artefacto. La solución de fondo es pasar `kind` y `label` por separado en toda la cadena (Fase 2).

## Fase 1 — Menos pasos (objetivo del producto)

**Estado: hecha y en `main`.** Incluye `go`, `revise`, el bucle drift → converge dentro de
`go --implement`, `next`, `status`, `--fallback` en toda la cadena y `--budget` global, cuyo saldo
restante se pasa también al paso en curso. La validación de extremo a extremo con cada proveedor sigue
siendo evidencia separada de los tests con harness simulados.

1. **`speckfish go "<idea|@brief>"`**: un solo comando que recorre el ciclo:
   - `init` si falta.
   - `--split` automático si el brief es grande.
   - specify → clarify (aceptando y registrando los valores por defecto) → plan → tasks → analyze.
   - Revisión EGM.
   - Se detiene antes de `implement`, salvo `--implement --yes`.
   - Luego drift.

   `pipeline` queda como alias. La salida es un resumen, no el volcado JSON actual (`cli.py:658`).
2. **Bucle revisión → corrección** (`revise`): pasa el `consolidated_review_report.md` al agente para que corrija `plan.md`/`tasks.md` y vuelva a revisar, hasta que no haya blockers o se agote `--max-rounds N`. Es lo que más aporta al unir EGM y Spec Kit.
3. **Bucle drift → converge**: el `DRIFT_REPORT` alimenta `converge`, que añade a `tasks.md` lo que falta, y `implement` reanuda. El ciclo se cierra solo.
4. **`speckfish next` / `go --resume`**: mira los artefactos de cada feature y ejecuta el siguiente paso que falta.
5. **`speckfish status`**: une `features`, `runs` y `show`. Muestra fase por feature, blockers de la última revisión, coste acumulado y siguiente comando sugerido.
6. **`--budget` por run**: tope global de dólares o créditos para toda la cadena, además del límite por paso.

## Fase 2 — Arquitectura

**Estado: hecha y en `main`.** Incluye `kind`/`label` separados, `registry.py`, `workspace.py`,
`run_batch` único, la tabla `HANDLERS` y `Harness.slash_commands`. Queda como seguimiento menor que el
harness centralice la generación completa del prompt (`h.render`) y que `run_interactive` use también la
etiqueta para sus resultados. El fallo de `speckfish review` sin flags que salía con 2 en silencio desde
#28 está corregido y tiene test.

- **Registro de pasos**: cada paso declara nombre, requisitos, salidas, schema, validador y clave de timeout. `go` y `next` salen del registro y desaparecen los `if step == ...` de `postprocess`.
- **El harness genera su propio prompt** (`h.render(kind, ...)`): elimina los seis `if h.name == "claude"` de `steps.py`.
- **Un único ejecutor de batches**: hoy hay tres casi iguales (`do_review_batch`, `do_drift_batch`, `do_feature_batch`).
- **Estado indexado por etiqueta**: `state.json` y `*.result.json` por `label`; los `batch*.json` dejan de ser un parche.
- **`cli.main`** (unas 320 líneas de if/elif): tabla de handlers, uno por comando.

## Fase 3 — Más potencia

- Revisión Goldfish ligera del spec antes de planificar (`--stage feature_spec`), opcional dentro de `go`.
- Features en paralelo con límite de concurrencia (ahora todo es en serie).
- `--fallback` aplicado a toda la cadena de `go`, no solo a los batches.
- Dividir `test_smoke.py` (~2.000 líneas) por módulo y añadir tests de extremo a extremo con un harness falso que escriba los artefactos.

## Fase 4 — Implementado con pruebas (done = evidencia, no casilla)

Idea tomada de [rsc-harness](https://github.com/ericrisco/rsc-harness) (ASDD: «sin evidencia no hay afirmación de hecho»),
con una ventaja que rsc no tiene: speckfish corre **fuera** del agente, así que puede ejecutar las comprobaciones él
mismo. Hoy una tarea está hecha cuando el agente (o `reconcile`) marca `- [x]`; ningún test lo respalda.

### 4.1 Done-check por tarea (formato)

Una tarea de `tasks.md` declara su comprobación con `` check: `<comando>` `` en su línea, o en una línea indentada
justo debajo:

```markdown
- [ ] T012 [P] [US1] Add the login route in src/auth.py check: `pytest tests/test_auth.py::test_login`
- [ ] T013 [US1] Reject a wrong password
  check: `pytest tests/test_auth.py::test_bad_password`
```

- `parse_tasks` añade `check` (str o `None`) y `refs` (ids `US\d+`, `FR-\d+`, `SC-\d+` citados en el texto).
- Los prompts de `tasks` y `implement` piden una comprobación ejecutable por tarea que cambia comportamiento, y
  avisan de que speckfish la ejecutará y desmarcará la tarea si falla.

### 4.2 `verify.py` — ejecutar y clasificar (determinista, sin agente)

`run_check(cmd, cwd, timeout)` ejecuta el comando en la raíz del proyecto, captura salida y código, con timeout
(`config verify_timeout`, por defecto 300 s). Clasificación por tarea:

| Estado | Significado | Cuenta como hecho |
|---|---|---|
| `proven` | falló antes del chunk y pasa después (red → green) | sí |
| `passing` | pasa ahora, sin medición previa (`speckfish verify` suelto) | sí |
| `vacuous` | ya pasaba **antes** de implementar: el check no prueba nada | aviso (fallo con `--strict`) |
| `failing` | código ≠ 0, timeout o comando inexistente | **no**: se desmarca la casilla |
| `not-run` | la tarea no tiene check | no verificada (nunca «pasada») |

Un timeout o un comando que no arranca es `failing`, nunca `passing` (no hay fail-open).

### 4.3 Dentro de `implement` (opt-in: `--verify` o `config verify=true`)

En `do_implement_chunk`: antes del chunk se ejecutan los checks de sus tareas (medición *red*); después, los de las
tareas marcadas. Una tarea marcada con check `failing` se **desmarca** (solo su casilla) y el veredicto lo dice; el
bucle la vuelve a mandar y la detección de estancamiento existente lo para si no avanza. Evidencia en
`.speckfish/runs/<id>/artifacts/verify-<feature>/` (`<task>.before.log`, `<task>.after.log`, `verify.json`).
Opt-in porque ejecuta comandos escritos en `tasks.md`: se imprimen antes de ejecutarse.

### 4.4 `speckfish verify [--feature X] [--strict]` — registro de cierre

Ejecuta los checks de todas las tareas marcadas de la feature y escribe `verification.md` + `verify.json` en la
run: por tarea su estado y su log; trazabilidad; lista de `[MANUAL]` y `not-run`. Código de salida: 0 si no hay
`failing` (ni `vacuous` con `--strict`), 1 si los hay, 2 si no hay `tasks.md`.

### 4.5 Trazabilidad (solo informe)

`trace.py`: ids `FR-xxx`/`SC-xxx`/`User Story N` de `spec.md` frente a los `refs` de `tasks.md`. Informa de
requisitos sin tarea y tareas sin requisito. **No bloquea** (bloquear de más también es un fallo).

### Fuera de esta fase

Lo que sigue a la verificación está en la Fase 5.

## Fase 5 — Revisión que converge, riesgo calculado y cola de decisiones

También tomada de rsc-harness (ASDD), adaptada a que speckfish orquesta desde fuera. Depende de la Fase 4
(toca `flow.py` y `cli.py` en los mismos sitios): se empieza cuando esa esté integrada. Orden interno: 5.1 y 5.2
(deterministas, baratas), luego 5.3, y 5.4 al final (es la única que gasta llamadas de agente).

### 5.1 `risk.py` — el riesgo lo decide el cambio, nunca el agente

Clasifica un diff (rutas cambiadas entre el `git_snapshot` de antes y el de después del chunk, más las líneas
añadidas) en un nivel:

| Nivel | Qué toca | Consecuencia |
|---|---|---|
| 0 | solo docs/texto (`*.md`, `docs/`, `*.txt`) | sin revisión |
| 1 | código normal | una revisión goldfish del chunk (5.4) |
| 2 | auth/sesiones/contraseñas, pagos, migraciones, `.github/workflows` y CI, secretos/`.env`, despliegue | revisión **y** entrada `blocking` en la cola: aprueba un humano |

- Tabla por defecto de patrones de ruta + patrones de contenido en lo añadido (hash de contraseñas, cookies de
  sesión, claves), para que el código de auth en `src/app.py` siga siendo nivel 2.
- `config risk_paths` añade patrones propios; nunca se puede bajar un nivel desde el prompt.
- `speckfish risk [--base <ref>]` lo imprime (nivel, rutas que lo provocan); `--json` para CI.

### 5.2 `ledger.py` — los hallazgos se registran y el bucle converge

Un `.speckfish/ledger.jsonl` append-only por proyecto, con entradas `finding`, `round` y `outcome`:

- **Ronda máxima 3** por ámbito (`<feature>/doc` para `revise`, `<feature>/<chunk>` para 5.4). La 4.ª se rechaza
  y el ámbito se **aparca** (5.3) en vez de seguir iterando. Sustituye al contador suelto de `advance`.
- **Sin repetidos**: un hallazgo es el mismo si comparte fichero y ≥ 50 % de palabras (Jaccard) con uno ya
  registrado, o la misma clase y ≥ 20 %. Se marca `repeat` y **no se vuelve a mandar** al agente que corrige.
- **Desenlace**: el que desaparece en la ronda siguiente se cierra como `fixed` automáticamente; el humano puede
  cerrar otros como `false|intentional|irrelevant` (`speckfish findings outcome <id> <desenlace>`).
- **Hallazgos sin ancla**: un blocker sin `fichero:línea` o sin escenario de fallo se marca `unanchored` en el
  informe. Solo informa: no cambia el código de salida de `review` (cambiar el gate existente es otra decisión).
- `speckfish findings [--feature X] [--stats]`: lista y ruido medido (repetidos, falsos, rondas por ámbito).

### 5.3 Cola de decisiones — aparcar, no bloquear

`specs/<feature>/decision-queue.md`, una línea por entrada y exactamente con esta forma:

```markdown
- [blocking] Q3 — <qué hay que decidir>, <evidencia (ruta)>, <tarea o ámbito>
- [review-after] Q4 — <supuesto tomado>, <dónde está registrado>, <tarea o ámbito>
```

- **`blocking`**: chunk de nivel 2, ámbito sin convergencia tras 3 rondas, tareas `BLOCKED:` del agente. Sus
  tareas pasan al conjunto `skip` de `implement_loop` y **el bucle sigue con las independientes**.
- **`review-after`**: los valores por defecto que asumió `clarify` (`questions.md`), checks `vacuous` de la
  Fase 4. Nunca paran nada; salen en el informe final.
- Solo un humano cierra una entrada: `speckfish decide Q3 --approve|--reject ["nota"]`. Si un paso de agente
  modifica el fichero (comparando snapshots, como ya hace `reconcile`), el paso falla.
- `status`, `report` y `verification.md` muestran las entradas abiertas. `verify` y `go` salen con 1 si queda
  alguna `blocking` abierta.

### 5.4 Revisión goldfish por chunk (opt-in: `implement --review-chunks`)

Tras cada chunk, según el nivel de 5.1:

1. Se escribe el diff del chunk a un fichero en la run (`chunk-<n>.diff`); el diff no entra en el prompt.
2. Revisión EGM con contexto limpio sobre ese diff + `spec.md` + las tareas del chunk y sus checks. El revisor
   contesta dos cosas: cumplimiento del spec (**falta**, **sobra** — comportamiento que ningún requisito pidió,
   siempre hallazgo —, **malinterpretado**) y calidad del código.
3. Los hallazgos van al ledger (5.2). Si hay blockers, un paso de corrección recibe solo los no repetidos; desde la
   ronda 2 se revisa solo el diff nuevo. Tras la 3.ª ronda sin converger → `blocking` y se aparca.
4. El brief del revisor nunca dice qué no señalar ni justifica decisiones (anti-prejuicio).

### Tests

Por cada pieza, con el harness falso existente: tabla de riesgo (incluido contenido de auth en un fichero
genérico), deduplicación y 4.ª ronda rechazada, desenlace `fixed` inferido, cola con las dos clases y `decide`,
el bucle que sigue con tareas independientes tras aparcar, y `--review-chunks` apagado sin cambios de
comportamiento.

## Orden recomendado

1. Fase 0 (1–2 PRs pequeños con tests de regresión).
2. Fase 2: registro de pasos y `kind`/`label` separados.
3. Fase 1 sobre esa base: `go`, `revise`, `next`, `status`.
4. Fase 3.
5. Fase 4 (independiente: se puede hacer ya).
6. Fase 5, sobre la Fase 4.

Hacerlo al revés montaría `go` sobre los batches rotos.
