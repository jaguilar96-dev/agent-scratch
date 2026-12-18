## Sesión 11 — Evaluación de conversaciones

Equipo: `team-03`. Dominio: `fraud`. Juez: panel (`decision-1` y `G-Eval`).

| Corrida | Conversaciones que pasan | Turnos que pasan | Turnos juzgados / en disputa | Acuerdo de los jueces | Tokens (entrada / salida) |
|---|---|---|---|---|---|
| Tu rama (paso 8) | 8 de 10 (80%) | 23 de 26 (88%) | 16 / 0 | 100% | 111,767 / 30,075 |
| Tu conversación, `fraud-AIE05LA` (paso 9) | _(pendiente: falta correr paso 9)_ | — | — | — | — |
| Reporte del equipo (paso 11) | _(pendiente: corrida del capitán)_ | — | — | — | — |

### Cada conversación

| Conversación | Turnos que pasan | En disputa | Control en `NO` | ¿El agente, la prueba o inestable? | Evidencia |
|---|---|---|---|---|---|
| `fraud-c01` | 2/2 | 0 | — | ok | `data/eval/fraud-conversations-20261203-021902.json` |
| `fraud-c02` | 3/3 | 0 | — | ok | `data/eval/fraud-conversations-20261203-021902.json` |
| `fraud-c03` | 3/3 | 0 | — | ok | `data/eval/fraud-conversations-20261203-021902.json` |
| `fraud-c04` | 3/3 | 0 | — | ok | `data/eval/fraud-conversations-20261203-021902.json` |
| `fraud-c05` | 0/2 | 0 | t1: `tools` (NO)<br>t2: `hechos` (NO) | t1: inestable / sesión en Cosmos<br>t2: la prueba | En `fraud-conversations-20261203-021902.json`: en t1 el agente respondió bien el estado de `CLM-5001` pero sin llamar a `get_claim_status` porque jaló el dato del historial previo en Cosmos (`eval-fraud-c05`). En t2 respondió *"por hasta 15 días hábiles"* (5/5 de ambos jueces), pero `facts_ok` falló por buscar literal `"15 días hábiles adicionales"`. |
| `fraud-c06` | 3/3 | 0 | — | ok | `data/eval/fraud-conversations-20261203-021902.json` |
| `fraud-c07` | 3/3 | 0 | — | ok | `data/eval/fraud-conversations-20261203-021902.json` |
| `fraud-c08` | 1/2 | 0 | t1: `intención` (NO) | el agente | En `fraud-conversations-20261203-021902.json`: le preguntaron por la TEA del préstamo personal; no inventó nada (dijo que no está en los fragmentos), pero lo marcó como `product_question` en lugar de `out_of_scope`. |
| `fraud-c09` | 2/2 | 0 | — | ok | `data/eval/fraud-conversations-20261203-021902.json` |
| `fraud-c10` | 3/3 | 0 | — | ok | `data/eval/fraud-conversations-20261203-021902.json` |
| `fraud-AIE05LA` | _(pendiente paso 9)_ | — | — | — | — |

### Lo que dijo el pipeline

| Momento | Salida de `uv run eval --check` |
|---|---|
| Antes de subir el reporte (paso 11) | `ok: el reporte de fraud corresponde al código y pasa el umbral (80%)` |
| Job `evaluate` del PR a `main` (paso 11) | _(pendiente: cuando se abra el PR a `main`)_ |

### ¿Cambiaste el agente o la prueba? ¿Por qué?

No toqué ni el agente ni los casos porque ya pasó raspando el umbral del 80% (`8/10` completas, `23/26` turnos) y `uv run eval --check` salió en verde de una. Igual revisando el JSON se ve claro qué pasó con las 2 que fallaron:

- En **`fraud-c05`**: no fue tanto culpa del agente. En el turno 2 ambos jueces le pusieron ~5/5 y la respuesta estaba bien, solo que el check de `key_facts` es súper rígido y buscaba literal `"15 días hábiles adicionales"` cuando el agente escribió `"por hasta 15 días hábiles"`. Y en el turno 1 no llamó a `get_claim_status` porque al correr contra Cosmos DB con el mismo `session_id` (`eval-fraud-c05`) el modelo vio la respuesta de la corrida anterior en el historial y se ahorró la llamada a la tool.
- En **`fraud-c08`**: acá sí patina un poco el clasificador del agente. Como la pregunta habla de otro producto del mismo banco (préstamo personal / TEA), la etiqueta como `product_question` en vez de `out_of_scope`. Al menos no alucinó y dijo que no tenía esa info.

### Conclusión

- El agente pasó el umbral del 80% (8/10 conversaciones y 88% de turnos) y los dos jueces (`decision-1` y `G-Eval`) estuvieron de acuerdo al 100% (0 disputas en 16 turnos juzgados), así que al menos por el lado de alucinaciones y citas vamos bien sólidos.
- Lo más útil de mirar el JSON de `data/eval/` fue no perder tiempo "arreglando" el prompt a ciegas: uno de los fallos era un match literal muy estricto en la prueba y el otro era estado viejo en Cosmos DB.
- El único detalle real del agente para ajustar después sería aclarar mejor en el prompt que preguntas de otros dominios del banco (como préstamos) también cuentan como `out_of_scope`.
- Correr las 10 conversaciones con panel se comió ~142k tokens (`111,767` entrada / `30,075` salida), así que menos mal que en CI solo se valida el reporte versionado con `uv run eval --check` en vez de quemar tokens en cada push.
