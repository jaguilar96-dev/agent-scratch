# Plan 2 · Conectar io-clientes al agente desplegado

**Objetivo.** Permitir que el cliente inicie sesión, abra varias conversaciones y vea la decisión del asesor en el chat correcto. El backend ya implementa el Bearer, la credencial de servicio y la identidad del cliente obtenida de su sesión.

**Dependencia.** Se puede preparar la configuración y probar el portal de inmediato. La aceptación en Azure requiere que `ca-agent-chat-03` atienda con las imágenes del run 79. La revisión `0000005` devuelve 404 al listar conversaciones y el portal lo presenta como 503.

## Ejecución

1. Configurar estas variables en el proceso del **backend**. En Azure, inyectar el secreto mediante una referencia con el mismo valor que tiene el agente.

| Variable | Valor |
|---|---|
| `AGENT_URL` | `https://ca-agent-chat-03.icybush-2ea2dfc1.eastus2.azurecontainerapps.io` |
| `AGENT_SCOPE` | `api://75a6aac0-0069-4557-8390-88b0d3b011a3/.default` |
| `IO_CLIENTES_TOKEN` | Secreto exclusivo de `io-clientes`. |

2. Desde la PC hacia Azure, usar la cuenta autorizada con `az login`. Para el backend desplegado, habilitar y autorizar su identidad administrada. Con agente totalmente local, conservar `http://127.0.0.1:8000` y scope vacío. No entregar a este portal las credenciales del asesor ni del Banco Demo.
3. Compilar el frontend con `npm.cmd run build` y ejecutar `.\.venv\Scripts\python.exe -m unittest discover -s tests -v` en el proyecto preparado. Mantener `X-Cliente-Id` derivado de la sesión y `X-IO-Clientes-Token` en las llamadas al agente.
4. Una vez desplegado el agente, probar `GET /health` y `GET /clientes/{cliente_id}/conversaciones` desde el backend. Luego iniciar sesión en `/cliente`, crear dos conversaciones de la misma cuenta y pedir una acción sensible distinta en cada una. Entregar sus identificadores de demo al responsable de `io-asesor`.

## Criterios de aceptación

| Prueba | Resultado esperado |
|---|---|
| Salud y listado con la identidad del backend | 200 en ambas llamadas. |
| Crear, abrir y enviar un mensaje | 201 al crear. El detalle y el envío devuelven 200. |
| Reabrir ambos chats después de que el asesor apruebe una solicitud y rechace la otra | Cada decisión aparece exactamente una vez en su chat y sigue visible tras un nuevo login. |
| Abrir los dos UUID desde una segunda cuenta de demo | 404 en ambos detalles. |

Si vuelve un 502 o 503, guardar hora, ruta, estado original del agente y `X-Correlation-Id`. Un 404 en el listado pide revisar la versión desplegada. El 404 al consultar el chat de otra cuenta es el resultado correcto.
