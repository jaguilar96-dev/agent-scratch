"""Skill iO ejecutada por Microsoft Agent Framework, con herramientas de solo lectura."""
import json
import time
from datetime import date
from pathlib import Path
from typing import Literal

from agent_framework import Agent, Message, tool
from agent_framework.openai import OpenAIChatCompletionClient
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from openai import AsyncOpenAI
from opentelemetry import trace
from pydantic import BaseModel

from agent.domain.models import Usage
from agent.infrastructure.llm.agent_framework_runtime import _async_key
from agent.infrastructure.llm.credentials import build_credential
from agent.infrastructure.search.hybrid import keyword_scores
from proyecto_final.mcp_io import Resultado

ROOT = Path(__file__).resolve().parent
GUIA = ROOT / "guia_io.md"


class Intencion(BaseModel):
    accion: Literal["buscar", "pedir_datos", "guia", "reconocido", "bloqueo", "ayuda", "despedida", "fuera_de_alcance"]


class FraudeIO:
    def __init__(self, config):
        self.skill = (ROOT / "skill_fraude_io.md").read_text(encoding="utf-8")
        self.secciones = [parte.strip().split("\n", 1) for parte in GUIA.read_text(encoding="utf-8").split("\n## ")[1:]]
        self.sdk = AsyncOpenAI(base_url=config.endpoint.rstrip("/") + "/openai/v1/",
                               api_key=_async_key(build_credential(config.auth_provider, config.api_key)),
                               timeout=config.timeout_s, max_retries=config.max_retries)
        self.client = OpenAIChatCompletionClient(model=config.deployment, async_client=self.sdk)
        self.client.function_invocation_configuration["max_iterations"] = 4

    def recuperar(self, pregunta):
        puntajes = keyword_scores(pregunta, [titulo + " " + texto for titulo, texto in self.secciones])
        titulo, texto = self.secciones[max(range(len(puntajes)), key=puntajes.__getitem__)]
        return {"seccion": titulo, "texto": texto.strip().replace("**", "")}

    async def conversar(self, mensajes, titular, url_mcp):
        inicio = time.perf_counter()
        resultado = fragmento = None
        fallo_mcp = False

        @tool
        async def buscar_consumo(monto: float, moneda: str = "PEN", fecha: str = "", descripcion: str = "") -> str:
            """Consulta un cargo del titular. Fecha opcional YYYY-MM-DD y descriptor opcional."""
            nonlocal resultado, fallo_mcp
            args = {"monto": monto, "moneda": moneda}
            if fecha:
                args["fecha"] = date.fromisoformat(fecha).isoformat()
            if descripcion:
                args["descripcion"] = descripcion
            transporte = StreamableHttpTransport(url_mcp, headers={"X-Demo-Cliente": titular})
            try:
                with trace.get_tracer("agent.io").start_as_current_span("io.mcp.buscar_consumo", record_exception=False):
                    async with Client(transporte) as cliente:
                        r = await cliente.call_tool("buscar_consumo", args)
                    resultado = Resultado.model_validate(r.structured_content)
            except Exception:
                fallo_mcp = True
                return "Consulta no disponible."
            return resultado.model_dump_json()

        @tool
        def consultar_guia(pregunta: str) -> str:
            """Busca el procedimiento de la demo y su sección citable."""
            nonlocal fragmento
            fragmento = self.recuperar(pregunta)
            return json.dumps(fragmento, ensure_ascii=False)

        agente = Agent(self.client, instructions=self.skill, tools=[buscar_consumo, consultar_guia])
        salida = await agente.run([Message(m["role"], [m["content"]]) for m in mensajes],
                                  options={"response_format": Intencion})
        if fallo_mcp:
            raise ConnectionError("No se pudo consultar el MCP de consumos.")
        accion = Intencion.model_validate(salida.value).accion
        tokens = salida.usage_details or {}
        uso = Usage(prompt_tokens=tokens.get("input_token_count") or 0, completion_tokens=tokens.get("output_token_count") or 0,
                    llm_calls=sum(m.role == "assistant" for m in salida.messages) or 1,
                    latency_ms=int(1000 * (time.perf_counter() - inicio)))
        if accion == "guia" and fragmento is None:
            fragmento = self.recuperar(mensajes[-1]["content"])
        return accion, uso, resultado if accion == "buscar" else None, fragmento
