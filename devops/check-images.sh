#!/usr/bin/env bash
set -euo pipefail

agent_image=${1:?Falta la imagen runtime}
mcp_image=${2:?Falta la imagen mock-mcp}
bank_image=${3:?Falta la imagen bank-api}
bank="demo-bank-$$"
mcp="demo-mcp-$$"
agent="demo-agent-$$"
index="demo-index-$$"

cleanup() {
  local status=$?
  if (( status != 0 )); then
    docker logs "$bank" >&2 || true
    docker logs "$mcp" >&2 || true
    docker logs "$agent" >&2 || true
  fi
  docker rm -f "$agent" "$mcp" "$bank" >/dev/null 2>&1 || true
  docker volume rm "$index" >/dev/null 2>&1 || true
}
trap cleanup EXIT

wait_healthy() {
  local name=$1 attempt status
  for (( attempt=0; attempt<30; attempt++ )); do
    status=$(docker inspect --format '{{.State.Status}}/{{.State.Health.Status}}' "$name")
    case "$status" in
      running/healthy) return 0 ;;
      running/starting) sleep 2 ;;
      *) break ;;
    esac
  done
  echo "::error::$name no quedó disponible ($status)." >&2
  return 1
}

# Los tres comparten localhost, igual que en la réplica de Azure. El token es exclusivo de esta prueba.
docker run -d --name "$bank" -e BANK_API_TOKEN=ci-demo-bank "$bank_image"
wait_healthy "$bank"
docker run -d --name "$mcp" --network "container:$bank" \
  -e BANK_API_URL=http://127.0.0.1:8300 -e BANK_API_TOKEN=ci-demo-bank "$mcp_image"
wait_healthy "$mcp"

# Un único fragmento local permite arrancar con el CMD real, sin credenciales de Azure.
docker volume create "$index" >/dev/null
docker run --rm -i --network none --user root -v "$index:/ci-data" \
  -e KNOWLEDGE_BASE=local -e INGEST_DATA_DIR=/ci-data \
  "$agent_image" sh -ec 'python -; chown -R app:app /ci-data' <<'PY'
from uuid import uuid4

from agent.domain.knowledge import Chunk
from agent.infrastructure.bootstrap import build_knowledge_base
from agent.infrastructure.config.settings import Settings

build_knowledge_base(Settings()).publish([
    Chunk(id=str(uuid4()), content="Documento de prueba", content_vector=[1.0],
          doc_type="faq", section="CI", source="ci")
])
PY

docker run -d --name "$agent" --network "container:$bank" -v "$index:/ci-data" \
  -e KNOWLEDGE_BASE=local -e INGEST_DATA_DIR=/ci-data \
  -e AZURE_OPENAI_ENDPOINT=http://127.0.0.1:1 -e FOUNDRY_AUTH_PROVIDER=api_key -e FOUNDRY_API_KEY=ci \
  -e MCP_URL=http://127.0.0.1:8200/mcp -e BANK_API_URL=http://127.0.0.1:8300 \
  -e BANK_API_TOKEN=ci-demo-bank "$agent_image"
wait_healthy "$agent"

docker exec -i "$agent" python - <<'PY'
import json

from agent.domain.models import ToolCall, ToolStatus
from agent.infrastructure.config.settings import Settings
from agent.infrastructure.mcp.mcp_tools import McpTools

tools = McpTools(Settings().mcp.url, "fraud")
result = tools.call(ToolCall(
    id="ci-movement",
    name="get_transaction_details",
    arguments={"customer_id": "CUS-1001", "reference": "OP-781245"},
))
assert result.status == ToolStatus.OK, result.content
assert json.loads(result.content)["service"] == "YouTube Premium", result.content
print("El agente consultó el movimiento de prueba vía MCP y API SQLite.")
PY
