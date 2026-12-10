# agent-scratch

Agente conversacional bancario del **Banco Demo** (ficticio), construido paso a paso en el Workshop IA Engineers.
Cada equipo lo adapta a su dominio y lo hace crecer sesión a sesión hasta la v1.0.

## Objetivo

Un agente que atiende a los clientes del banco por consola y por API:

- **Conversa (T1):** entiende la intención del cliente y responde con un contrato tipado, con memoria por sesión.
- **Sabe (T2):** responde con el conocimiento del banco (RAG sobre el corpus de su dominio) y cita sus fuentes.
- **Actúa (T3):** consulta datos con tools MCP y ejecuta la acción sensible de su dominio solo con aprobación humana.
- **Opera (T4):** desplegado en Azure, observable, evaluado y protegido.

Dominios: `fraud`, `fees`, `cards`, `loans` y `support` (variable `DOMAIN`).

Despliegue en Azure con GitHub Actions: [devops/DESPLIEGUE.md](devops/DESPLIEGUE.md).

## En qué va

| Versión | Qué hace el agente | Estado |
|---|---|---|
| `main` | arquetipo: capas, contratos y `TODO` por sesión | ✅ |
| `t1-s1` | `/chat` con respuesta tipada contra el mock de Foundry | ✅ |
| `t1-s2` = `t1-v0.1` | historial por sesión, errores tipados, consumo por turno y Entra ID | ✅ |
| `t2-s3` | ingesta del corpus del dominio e índice local | ✅ |
| `t2-s4` | retrieval híbrido (Qdrant local o Azure AI Search) y RAG con citas en `/chat` | ✅ |
| `t2-s5` = `t2-v0.2` | golden set de 30 casos por dominio, juez (G-Eval o decision-1) y datos personales enmascarados | ✅ |
| `t3-*` → `t3-v0.3` | tools MCP, memoria y aprobación humana | ⏳ |
| `t4-*` → `t4-v0.4` | despliegue, trazas, evaluaciones y guardrails | ⏳ |
| `v1.0` | integración final | ⏳ |

Esta copia está en `t2-s5`. Para saber en qué versión está la tuya: `git describe --tags`.

## Requisitos

| Herramienta | Desde |
|---|---|
| Python 3.12, [uv](https://docs.astral.sh/uv/) y Git | la sesión 1 |
| Azure CLI y acceso a Microsoft Foundry (`gpt-5-mini`, `text-embedding-3-small`) | la sesión 2 |
| Azure AI Search (opcional en local: Qdrant) | la sesión 4 |
| Docker | el tema 4 |

## Levantarlo

```bash
copy .env.example .env
uv sync
uv run pytest
uv run python dev/mock_foundry.py
uv run uvicorn dev.api.bank_api:create_app --factory --host 127.0.0.1 --port 8300
uv run python dev/mcp/mock_mcp.py
uv run uvicorn agent.infrastructure.bootstrap:create_app --factory
uv run python dev/chat.py
```

Levanta los servicios en ese orden, cada uno en su propia terminal. `.env.example` apunta a los servicios locales, así que no hace falta Azure.

El paso a paso de cada sesión (configuración, ejecución, pruebas y problemas frecuentes) está en el repo de labs del workshop.

### API del Banco Demo con SQLite

El MCP consulta los movimientos en la API del Banco Demo. El agente usa la misma API para guardar las acciones pendientes, la decisión del asesor y el resultado de la ejecución. `BANK_API_URL` apunta a esa API y `MCP_URL` apunta al servidor de tools.

La API prepara `data/bank.sqlite3` al arrancar. Si la tabla de movimientos no existe, carga los 157 movimientos de ejemplo. Puedes ejecutar la misma inicialización con `uv run python -m dev.api.database`. Para demos y pruebas de aprobación, configura `BANK_DB_PATH` con una copia local fuera de Git. Si configuras `BANK_API_TOKEN`, usa el mismo valor en la API, el MCP y el agente.

Docker Compose guarda SQLite en el volumen `bank-data`, que monta el servicio `bank-api`. Para levantar los mocks y el agente con el corpus ya publicado, usa `docker compose -f devops/compose.yaml -f devops/compose.mock.yaml up --build agent`.

Con `DOMAIN=fraud`, prueba en el chat «Soy CUS-1001. No reconozco la operación OP-781245 por S/ 24.90 del 15/10/2026. Veo GOOG*YT. ¿Qué es y ya me lo cobraron antes?». La consulta de detalle identifica YouTube Premium y el historial devuelve los seis cobros del comercio entre mayo y octubre de 2026. En `io-clientes`, el código de cliente ya viene de la sesión.

### Conversaciones de io-clientes

Configura `IO_CLIENTES_TOKEN` en el agente y en el servidor del portal. El servidor envía `X-IO-Clientes-Token` y `X-Cliente-Id` en cada solicitud. Obtiene el cliente de la sesión autenticada y conserva el token fuera del navegador. El identificador de la ruta debe coincidir con el encabezado.

| Método y ruta | Respuesta |
| --- | --- |
| `POST /clientes/{cliente_id}/conversaciones` | `201` con `id`, `title` y `updatedAt`. Crea el chat vacío. |
| `GET /clientes/{cliente_id}/conversaciones` | Metadatos ordenados por actividad descendente. |
| `GET /clientes/{cliente_id}/conversaciones/{id}` | Metadatos y `messages` visibles, con citas en las respuestas que las tengan. |
| `POST /chat` y `POST /chat/stream` | Reciben `{"session_id":"<uuid del chat>","message":"<texto del cliente>"}`. En solicitudes del portal, la respuesta y el stream reservan los datos internos de las tools al agente. |

Los chats ajenos o inexistentes devuelven `404`. El historial conserva «Consulta reservada» y la respuesta del agente cuando el guardrail bloquea el turno. Con Cosmos configurado, los chats del portal sobreviven a un reinicio del agente. Las sesiones previas de consola siguen disponibles por su UUID original.

`POST /chat/actions` recibe el mismo `session_id`, el `action_id` y `decision` (`approve` o `reject`). El servicio del asesor envía `X-Agent-Advisor-Token` con el valor de `AGENT_ADVISOR_TOKEN`, distinto de `IO_CLIENTES_TOKEN`. La decisión queda en SQLite y el cliente puede ver el resultado al volver a abrir el chat. Si falla la escritura en Cosmos después de guardar el resultado, el asesor puede repetir la misma decisión para recuperar el mensaje sin volver a ejecutar la acción. Para aprobar desde `dev/chat.py` con esta protección activa, exporta `AGENT_ADVISOR_TOKEN` también en la terminal de la consola.

### Bandeja del asesor

| Método y ruta | Respuesta |
| --- | --- |
| `GET /asesor/solicitudes?estado=pendiente&limit=50&offset=0` | Lista `items` ordenada por fecha descendente y clave. Usa `estado=atendida` para consultar decisiones y `next_offset` para avanzar. |
| `GET /asesor/solicitudes/{session_id}/{action_id}` | Expediente con el historial visible, los últimos cuatro dígitos cuando la acción identifica la tarjeta y la auditoría de la decisión. Devuelve `404` si la solicitud no tiene una conversación de cliente verificada. |

Ambas rutas requieren `X-Agent-Advisor-Token`. El servidor de `io-asesor` envía en `POST /chat/actions` el campo opcional `advisor` a partir de su sesión autenticada y puede agregar `reason`. SQLite registra ambos campos con la primera decisión. Reinicia Banco Demo junto con el agente para aplicar la migración automática del esquema de SQLite.

## Arquitectura

```
src/agent/
├── domain/          contratos y puertos; no importa nada externo
├── application/     casos de uso; solo conocen los puertos
└── infrastructure/  API, Foundry, búsqueda, persistencia, configuración y bootstrap
dev/                 API del Banco Demo, MCP simulado, mock de Foundry y cliente de consola
devops/              contenedor y compose
```

Las dependencias van `infrastructure → application → domain`, nunca al revés.
