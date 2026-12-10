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
uv run uvicorn agent.infrastructure.bootstrap:create_app --factory
uv run python dev/chat.py
```

El mock de Foundry, el agente y el chat corren cada uno en su propia terminal. `.env.example` apunta al mock, así que no hace falta Azure.

El paso a paso de cada sesión (configuración, ejecución, pruebas y problemas frecuentes) está en el repo de labs del workshop.

### Movimientos demo con SQLite

Ejecuta `uv run python dev/mcp/mock_mcp.py` en su propia terminal y configura `MCP_URL=http://127.0.0.1:8200/mcp` en el agente. El MCP inicializa 157 movimientos ficticios en `data/bank.sqlite3`. El agente usa el mismo archivo para las acciones que esperan la decisión del asesor. El primer arranque actualiza el esquema y conserva los movimientos existentes.

`BANK_DB_PATH` permite indicar un archivo SQLite de trabajo. Para demos y pruebas de aprobación, apunta a una copia local fuera de Git y usa esa ruta tanto en el agente como en el MCP. Docker Compose guarda la base del agente en el volumen `bank-data`.

Con `DOMAIN=fraud`, prueba en el chat «Soy CUS-1001. No reconozco la operación OP-781245 por S/ 24.90 del 15/10/2026. Veo GOOG*YT. ¿Qué es y ya me lo cobraron antes?». La consulta de detalle identifica YouTube Premium y el historial devuelve los seis cobros del comercio entre mayo y octubre de 2026. En `io-clientes`, el código de cliente ya viene de la sesión.

## Arquitectura

```
src/agent/
├── domain/          contratos y puertos; no importa nada externo
├── application/     casos de uso; solo conocen los puertos
└── infrastructure/  API, Foundry, búsqueda, persistencia, configuración y bootstrap
dev/                 herramientas locales: mock de Foundry y cliente de consola
devops/              contenedor y compose
```

Las dependencias van `infrastructure → application → domain`, nunca al revés.
