# Despliegue en Azure (CI/CD)

Cada equipo despliega su agente desde su fork con GitHub Actions (`.github/workflows/deploy-agent.yaml`). El workflow no usa
secretos: GitHub le da un token OIDC y Azure solo lo acepta si viene de **este repo y de la rama `main`**.

| Evento | Qué corre |
|---|---|
| Pull request, push a `solution`, tags `t*-v*` | tests en contenedor. Los PR hacia `main` también validan el reporte de evals si `DOMAIN` está configurado. |
| Push a `main` o ejecución manual desde `main` | tests, validación del reporte de evals, comprobación de las tres imágenes y publicación en ACR. Se entrega un manifiesto para aplicar la revisión desde Terraform. |

Cada integrante trabaja en su rama y abre un pull request. El líder hace el merge. La publicación con OIDC se ejecuta desde `main`.

## Configuración (una vez, la hace el líder del equipo)

1. En el fork: **Actions → habilitar workflows** (en un fork vienen desactivados).
2. **Settings → Secrets and variables → Actions → Variables**: las 6 variables que entrega el instructor para tu equipo
   (`ci_handoff`) más `DOMAIN`. Son variables, no secretos.

| Variable | Valor |
|---|---|
| `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID` | identidad de CI de tu equipo y su suscripción |
| `ACR_LOGIN_SERVER` | registro de imágenes (`<nombre>.azurecr.io`) |
| `RESOURCE_GROUP` | `rg-team-NN` |
| `CONTAINER_APP` | `ca-agent-chat-NN` (de aquí sale el prefijo `team-NN/` para las tres imágenes) |
| `DOMAIN` | dominio de tu equipo (tabla de abajo) |

Sin `ACR_LOGIN_SERVER`, el workflow omite la publicación. Para publicar, la identidad de CI debe escribir en los tres repositorios dentro de `team-NN/` y la identidad de la Container App debe poder leerlos.

| `DOMAIN` | Dominio del temario | Equipos |
|---|---|---|
| `fees` | tarifario-comisiones | 01 y 06 |
| `cards` | tarjeta-credito | 02 y 07 |
| `fraud` | fraude-bloqueo-reclamos | 03 y 08 |
| `loans` | prestamos | 04 y 09 |
| `support` | atencion-faq | 05 y 10 |

## Qué pone Azure y qué pone la imagen

El workflow **no** fija variables de entorno: las pone Terraform en la Container App de tu equipo, y un `apply` revertiría las que
añadiera el CI. El agente las recibe con estos nombres:

| Variable | La pone | Uso |
|---|---|---|
| `AZURE_OPENAI_ENDPOINT` | Terraform | endpoint de Foundry; el `CMD` de la imagen lo copia a `FOUNDRY_ENDPOINT` si esta no está definida |
| `AZURE_CLIENT_ID` | Terraform | identidad administrada del equipo (`DefaultAzureCredential`) |
| `TEAM_ID`, `APPLICATIONINSIGHTS_CONNECTION_STRING` | Terraform | equipo y trazas |
| `COSMOS_*`, `SEARCH_ENDPOINT`, `SEARCH_INDEX`, `MCP_URL`, `MCP_SCOPE`, `KEY_VAULT_URI` | Terraform | los bloques de T2, T3 y T4 (coinciden con el prefijo de su bloque de settings) |
| `BANK_API_URL`, `BANK_API_TOKEN` | Configuración del despliegue | URL interna y token de la API que registra las acciones que revisa el asesor |
| `DOMAIN` | la imagen (`--build-arg DOMAIN`, variable `DOMAIN` del repo) | prompt del dominio |
| `FOUNDRY_AUTH_PROVIDER=entra_id` | la imagen | sin api key: Managed Identity |
| `KNOWLEDGE_BASE=azure_search` | la imagen | la imagen no lleva `data/`: el índice es el de AI Search (`SEARCH_*`) |
| `AGENT_RUNTIME=agent_framework` | la imagen | el runtime con el que terminan las sesiones 7 y 8 |
| `GUARDRAILS=decision` | la imagen | S12: decision-1 revisa cada mensaje y cada respuesta; si decision-1 no responde, el turno falla (no se atiende sin guardia) |
| `GUARD_THRESHOLD` | el código (`settings.py`, por defecto 0.5) | S12: el umbral calibrado con `uv run eval --guardrail` |

## Entrega al pipeline de Terraform

El CI construye `agent`, `bank-mcp` y `bank-api` con el SHA del commit. Para comprobarlos, arranca las tres imágenes compartiendo `localhost` y consulta un movimiento demo por MCP contra SQLite. Usa un índice local mínimo. La verificación de AI Search, Foundry y Cosmos se hace en Azure.

Cada imagen se publica como `<ACR_LOGIN_SERVER>/team-NN/<imagen>:<sha>`. En el resumen de la ejecución, descargar el artefacto `container-app-images-<sha>-<intento>`. Su `container-app-images.json` contiene `git_sha`, `resource_group`, `container_app` y las tres referencias inmutables en `images`.

En el Terraform del workshop, usar `images.agent`, `images["bank-mcp"]` e `images["bank-api"]` como referencias de los tres contenedores del mismo template y aplicar la revisión desde el pipeline autorizado. Confirmar la disponibilidad de la revisión y ejecutar la prueba funcional en Azure.

| Contenedor | Configuración del template |
|---|---|
| `agent` | Ingress único hacia `8000`, `MCP_URL=http://127.0.0.1:8200/mcp`, `MCP_SCOPE` vacío y `BANK_API_URL=http://127.0.0.1:8300` |
| `bank-mcp` | Puerto interno `8200` y `BANK_API_URL=http://127.0.0.1:8300` |
| `bank-api` | Puerto interno `8300` y `BANK_DB_PATH=/var/lib/agent/bank.sqlite3` |

Usar una réplica por revisión para la demo. Dar a los tres contenedores el mismo `BANK_API_TOKEN` por referencia a secreto. SQLite se inicializa con datos de ejemplo cuando se recrea la réplica.

## Actualizar tu fork con estos cambios

El pipeline vive en `.github/workflows/deploy-agent.yaml` y `devops/`. Al incorporar cambios de `upstream`, conservar la publicación de las tres imágenes de la demo.

```bash
git remote add upstream <url del repo base>    # una sola vez
git fetch upstream
git switch -c actualizar-pipeline
git merge upstream/main
git push -u origin actualizar-pipeline         # y abre un pull request hacia main
```
