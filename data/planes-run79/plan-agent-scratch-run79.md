# Plan 1 · Desplegar agent-scratch en Azure

**Objetivo.** Hacer que `ca-agent-chat-03`, en `rg-team-03`, atienda las rutas de los portales con las tres imágenes ya publicadas por el [run 79](https://github.com/jaguilar96-dev/agent-scratch/actions/runs/48501195059). El cambio pertenece al Terraform del workshop, que se mantiene fuera del repositorio del agente.

**Punto de partida.** La revisión `ca-agent-chat-03--0000005` recibe el 100 % del tráfico. Ejecuta únicamente el contenedor `agent-chat` con la imagen `team-03/agent:421757728bfdf2402339906d7823661e914c7e51`. Desde la PC del operador, `/health` dio 401 sin Bearer y 200 con Bearer. Los dos listados dieron 404 porque el SHA activo carece de esas rutas. Esto explica el 503 de los listados. El 502 anterior requiere el registro de la petición original.

## Ejecución

1. Entregar al responsable de Terraform el [manifiesto de digests](https://github.com/jaguilar96-dev/agent-scratch/actions/runs/48501195059/artifacts/16379294279) del SHA `1480b0f9f6849152ea112f624ceb484b1d8c4b15`. Reutilizar las imágenes publicadas en `acrworkshopjsu3.azurecr.io/team-03/`. Conservar la configuración de la revisión anterior para reversión.
2. Incorporar las tres referencias inmutables al mismo template. Conservar la identidad del agente y la configuración de Cosmos DB, AI Search y Foundry.

| Contenedor | Imagen del manifiesto | Configuración |
|---|---|---|
| Agente (puede conservar el nombre `agent-chat`) | `images["agent"]` | Ingress en 8000. `MCP_URL=http://127.0.0.1:8200/mcp`, `MCP_SCOPE` vacío y `BANK_API_URL=http://127.0.0.1:8300`. |
| `bank-mcp` | `images["bank-mcp"]` | Puerto interno 8200. `BANK_API_URL=http://127.0.0.1:8300`. |
| `bank-api` | `images["bank-api"]` | Puerto interno 8300. `BANK_DB_PATH=/var/lib/agent/bank.sqlite3`. |

3. Inyectar en el agente dos referencias a secretos distintos, `IO_CLIENTES_TOKEN` y `AGENT_ADVISOR_TOKEN`. Compartir `BANK_API_TOKEN` únicamente entre los tres contenedores internos. Coordinar con ambos portales los valores y cualquier rotación sin incluirlos en Git ni en los logs.
4. Mantener Easy Auth, la audiencia actual y el acceso de los operadores. Coordinar con el administrador de Entra la autorización de la identidad administrada de cada portal. La prueba con el usuario de la PC solo acredita el acceso de ese usuario.
5. Revisar el plan de Terraform y aplicarlo mediante el pipeline del workshop. Para esta demo con SQLite efímero, mantener una réplica y evitar repartir tráfico entre dos bases distintas. Verificar que la nueva revisión esté lista y reciba el 100 % del tráfico. Una sustitución de réplica puede reinicializar los datos bancarios de la demo.

## Criterios de aceptación

- Ejecutar `.\devops\diagnosticar-agente.ps1 -UsarDotEnv` en la consola autorizada. La revisión con tráfico debe mostrar `COINCIDE` en las tres imágenes, una réplica lista y puerto 8000.
- Desde cada backend, `/health` y su listado deben devolver 200 con su identidad y secreto. Con un Bearer autorizado, el agente debe devolver 401 al presentar un secreto incorrecto o cruzado. Verificar desde la PC que `dev/chat.py` sigue pudiendo conversar.
- Registrar revisión, SHA, pesos y estados HTTP. Compartir la revisión con los responsables de los planes 2 y 3. Si falla el arranque o una dependencia, revisar los logs de la nueva revisión antes de promoverla. Si ya recibe tráfico, restaurar la configuración anterior mediante Terraform. La reversión no recupera SQLite.
