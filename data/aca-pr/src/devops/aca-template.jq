# JSON Merge Patch. Nunca enviar configuration.secrets ni identity en el PATCH.
def envs($new):
  .env = ([ (.env // [])[] | select(.name as $name | all($new[]; .name != $name)) ] + $new);
def plain($name; $value): {name: $name, value: $value};
def secret($name; $ref): {name: $name, secretRef: $ref};
def readiness($probe):
  if any((.probes // [])[]; .type == "Readiness") then .
  else .probes = ((.probes // []) + [({type: "Readiness"} + $probe)]) end;
def http($port): {httpGet: {path: "/health", port: $port}};
def runtime($img; $cpu; $memory):
  .image = $img | .resources.cpu //= $cpu | .resources.memory //= $memory
  | del(.resources.ephemeralStorage); # devuelto por ARM, de solo lectura
def agent:
  runtime($agent_image; 0.5; "1Gi")
  | envs([plain("MCP_URL"; "http://127.0.0.1:8200/mcp"), plain("MCP_SCOPE"; ""),
          plain("BANK_API_URL"; "http://127.0.0.1:8300"), secret("BANK_API_TOKEN"; "bank-api-token"),
          secret("IO_CLIENTES_TOKEN"; "io-clientes-token"), secret("AGENT_ADVISOR_TOKEN"; "agent-advisor-token")])
  | readiness(http(8000));
def mcp:
  runtime($mcp_image; 0.25; "0.5Gi")
  | envs([plain("BANK_API_URL"; "http://127.0.0.1:8300"), secret("BANK_API_TOKEN"; "bank-api-token")])
  | readiness({tcpSocket: {port: 8200}});
def bank:
  runtime($api_image; 0.25; "0.5Gi")
  | envs([plain("BANK_DB_PATH"; "/var/lib/agent/bank.sqlite3"), secret("BANK_API_TOKEN"; "bank-api-token")])
  | readiness(http(8300));

.properties.template.containers as $current
| if ([ $current[] | select(.name == "agent" or .name == "agent-chat") ] | length) != 1
  then error("Se esperaba un contenedor del agente llamado agent o agent-chat.")
  else . end
| ($current
   + (if any($current[]; .name == "bank-mcp") then [] else [{name: "bank-mcp"}] end)
   + (if any($current[]; .name == "bank-api") then [] else [{name: "bank-api"}] end)
   | map(if .name == "agent" or .name == "agent-chat" then agent
         elif .name == "bank-mcp" then mcp
         elif .name == "bank-api" then bank
         else del(.resources.ephemeralStorage) end)
  ) as $containers
| {properties: {template: {containers: $containers, scale: {minReplicas: 1, maxReplicas: 1}}}}
