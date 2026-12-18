# Plan 3 · Habilitar la bandeja de io-asesor

**Objetivo.** Cargar la bandeja, abrir expedientes y registrar aprobaciones o rechazos con la identidad del asesor autenticado. El backend ya integra estas operaciones y soporta Bearer.

**Dependencia.** La revisión `ca-agent-chat-03--0000005` responde 404 a `GET /asesor/solicitudes`. El portal convierte ese estado en 503 al cargar la bandeja. La prueba funcional requiere la nueva revisión del agente y dos solicitudes pendientes creadas por `io-clientes`.

## Ejecución

1. Configurar las variables en el **backend** del portal.

| Variable | Valor |
|---|---|
| `AGENT_URL` | `https://ca-agent-chat-03.icybush-2ea2dfc1.eastus2.azurecontainerapps.io` |
| `AGENT_SCOPE` | `api://75a6aac0-0069-4557-8390-88b0d3b011a3/.default` |
| `AGENT_ADVISOR_TOKEN` | Referencia al mismo secreto del asesor que usa el agente. |

2. Retirar de `servidor.py` el valor predeterminado de `AGENT_ADVISOR_TOKEN` y comprobar que el portal informe si falta la configuración. Si ese valor estuvo vigente, rotarlo coordinadamente en el agente y el portal. Añadir una prueba con la variable ausente. Este hallazgo es independiente del 404 de Azure.
3. En Azure, habilitar y autorizar la identidad administrada de `io-asesor`. Desde la PC hacia Azure, usar `az login`. Para el agente local, fijar explícitamente `AGENT_URL=http://127.0.0.1:8000` y `AGENT_SCOPE` vacío. Mantener el secreto en el servidor y la identidad del asesor en su sesión.
4. Ejecutar `.\.venv\Scripts\python.exe -m pytest -q` en el proyecto preparado. Tras el despliegue del agente, verificar desde el backend `GET /health`, `GET /asesor/solicitudes?estado=pendiente` y el detalle de los dos expedientes.

## Criterios de aceptación

| Prueba | Resultado esperado |
|---|---|
| Abrir `/asesor`, listar pendientes y abrir los dos expedientes | Salud, listado y detalles devuelven 200 con la identidad y el secreto del asesor. |
| Aprobar la primera solicitud y rechazar la segunda con motivo | El portal llama a `POST /chat/actions`. La ruta de decisión del portal devuelve 204 para cada operación. |
| Revisar **Atendidas** | Ambos expedientes muestran la decisión correcta, el asesor y el motivo cuando corresponde. Verificar por separado el estado de ejecución bancaria. |
| Comprobar acceso y duplicados | La sesión vencida devuelve 401 al decidir. Ante un timeout, consultar el expediente antes de repetir. Cada decisión queda registrada una sola vez. |

Entregar a `io-clientes` los identificadores de las dos conversaciones y sus decisiones esperadas para verificar el historial. Si falla la bandeja, registrar el estado original y `X-Correlation-ID`, sin registrar tokens.
