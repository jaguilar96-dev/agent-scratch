"""Chat local de la demo. Arranque desde la raíz: uv run python -m proyecto_final.chat_io"""
import asyncio
import hashlib
import json
import os
from weakref import WeakValueDictionary
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException
from opentelemetry import trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from opentelemetry.trace import Status, StatusCode
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, StringConstraints

from agent.application.chat_service import REFUSAL
from agent.application.redaction import redact_personal_data
from agent.domain.errors import AgentError
from agent.infrastructure.bootstrap import build_guardrail, build_store, configure_telemetry
from agent.infrastructure.config.settings import GuardrailKind, Settings
from proyecto_final.mcp_io import cargar_clientes
from proyecto_final.fraude_framework import FraudeIO, GUIA


class ConfigIO(Settings):
    guardrails: GuardrailKind = GuardrailKind.DECISION


class Seleccion(BaseModel):
    cliente: str


class Mensaje(BaseModel):
    texto: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


tracer = trace.get_tracer("agent.io")


def particion(clave: UUID):
    return "io-chat-" + hashlib.sha256(clave.bytes).hexdigest()


def contexto_previo(turnos):
    mensajes = []
    for turno in turnos[-8:]:
        contexto = turno["respuesta"]
        if turno["resultado"]:
            contexto += "\n" + json.dumps(turno["resultado"], ensure_ascii=False)
        mensajes.extend([{"role": "user", "content": turno["texto"]},
                         {"role": "assistant", "content": contexto}])
    return mensajes


def crear_app():
    clientes = cargar_clientes()
    locks: WeakValueDictionary[UUID, asyncio.Lock] = WeakValueDictionary()
    config = ConfigIO()
    # Las URL de FastAPI contienen el identificador privado con el que el portal recupera el chat.
    desactivadas = os.environ.get("OTEL_PYTHON_DISABLED_INSTRUMENTATIONS", "").split(",")
    if "fastapi" not in desactivadas:
        os.environ["OTEL_PYTHON_DISABLED_INSTRUMENTATIONS"] = ",".join(filter(None, [*desactivadas, "fastapi"]))
    configure_telemetry(config)
    store = build_store(config.cosmos)
    skill = FraudeIO(config.foundry)
    calibracion = json.loads((GUIA.parent / "evals/calibracion.json").read_text(encoding="utf-8"))
    if calibracion["umbral"] is None:
        raise RuntimeError("La calibración iO requiere revisión antes de activar el umbral.")
    config.guard_threshold = float(os.getenv("IO_GUARD_THRESHOLD", calibracion["umbral"]))
    guardrail = build_guardrail(config)
    @asynccontextmanager
    async def vida(app):
        yield
        await skill.sdk.close()

    app = FastAPI(title="Chat iO", lifespan=vida)

    @app.exception_handler(AgentError)
    async def dependencia_error(request, error):
        return JSONResponse(status_code=503, content={"detail": "El almacenamiento del chat no está disponible."})

    def leer(clave: UUID):
        filas = store.get(particion(clave))
        if not filas:
            raise HTTPException(404, "La conversación no existe.")
        return filas

    async def bloqueado(revisar, *textos):
        span = trace.get_current_span()
        with tracer.start_as_current_span("io.guardrail", record_exception=False) as paso:
            try:
                veredicto = await asyncio.to_thread(revisar, *textos)
            except Exception as error:
                raise HTTPException(503, "El control de seguridad no está disponible. Intenta de nuevo.") from error
            paso.update_name(f"io.guardrail.{veredicto.layer.value}")
            paso.set_attribute("agent.guardrail.blocked", veredicto.blocked)
        span.set_attribute(f"io.guardrail.{veredicto.layer.value}.blocked", veredicto.blocked)
        if veredicto.blocked:
            span.set_attribute("agent.blocked", veredicto.layer.value)
        return veredicto.blocked

    @app.get("/")
    @app.get("/cliente")
    def pagina():
        return FileResponse(Path(__file__).with_name("cliente.html"))

    @app.get("/api/clientes")
    def opciones():
        return [{"id": clave, "nombre": c.nombre, "tarjeta": c.ultimos_cuatro} for clave, c in clientes.items()]

    @app.post("/api/sesiones")
    def iniciar(datos: Seleccion):
        if datos.cliente not in clientes:
            raise HTTPException(404, "Cliente inexistente.")
        clave = uuid4()
        store.append(particion(clave), {"cliente": datos.cliente})
        return {"sesion": clave, "persistente": bool(config.cosmos.endpoint)}

    @app.get("/api/sesiones/{clave}/historial")
    def historial(clave: UUID):
        filas = leer(clave)
        return {"cliente": filas[0]["cliente"], "turnos": [
            {k: fila.get(k) for k in ("texto", "respuesta", "resultado", "traceparent")} for fila in filas[1:]]}

    @app.post("/api/sesiones/{clave}/mensajes")
    async def conversar(clave: UUID, mensaje: Mensaje):
        with tracer.start_as_current_span("io.chat.turn", record_exception=False, set_status_on_exception=False) as span:
            try:
                return await turno(clave, mensaje, span)
            except Exception as error:
                span.set_status(Status(StatusCode.ERROR, type(error).__name__))
                raise

    async def turno(clave, mensaje, span):
        async with locks.setdefault(clave, asyncio.Lock()):
            filas = await asyncio.to_thread(leer, clave)
            if guardrail and await bloqueado(guardrail.check_input, mensaje.texto):
                return {"respuesta": REFUSAL, "resultado": None, "blocked": "input"}
            usuario = {"role": "user", "content": mensaje.texto}
            try:
                accion, uso, resultado, fragmento = await skill.conversar(
                    [*contexto_previo(filas[1:]), usuario], filas[0]["cliente"],
                    os.getenv("IO_MCP_URL", "http://127.0.0.1:8210/mcp"))
                span.set_attributes({"agent.intent": accion, "agent.runtime": "agent_framework", "gen_ai.usage.input_tokens": uso.prompt_tokens,
                                     "gen_ai.usage.output_tokens": uso.completion_tokens, "agent.llm_calls": uso.llm_calls,
                                     "agent.llm.latency_ms": uso.latency_ms})
            except ConnectionError as error:
                raise HTTPException(503, "No se pudo consultar el MCP local.") from error
            except Exception as error:
                raise HTTPException(503, "Foundry no respondió. Revisa la conexión y las credenciales.") from error
            identificado = filas[-1].get("identificado", False)
            if resultado is not None:
                identificado = resultado.estado == "identificado"
                if identificado:
                    respuesta = "Encontré el consumo. Revisa sus datos. ¿Reconoces esta operación?"
                elif resultado.coincidencias:
                    respuesta = "Hay varios cargos con esos datos. ¿Qué fecha o descriptor figura en tu aviso?"
                else:
                    respuesta = "No encontré movimientos con esos datos. ¿Puedes revisar el monto, moneda o fecha?"
            elif accion == "reconocido" and identificado:
                respuesta = "Gracias por confirmarlo. Cerramos la consulta sobre ese consumo."
                identificado = False
            elif accion == "despedida":
                respuesta = "¡Gracias a ti! Que tengas un buen día."
            elif accion == "guia":
                respuesta = f"{fragmento['texto']}\n\nFuente: Guía de atención iO · {fragmento['seccion']}."
            elif accion == "fuera_de_alcance":
                respuesta = "Esa consulta está fuera de mi alcance. Puedo ayudarte con tus consumos y el bloqueo de tu tarjeta."
            elif accion == "ayuda":
                respuesta = "Puedo ayudarte a revisar un consumo o a solicitar el bloqueo de tu tarjeta. ¿Qué necesitas?"
            elif accion == "bloqueo":
                respuesta = "Para enviar el caso al asesor, selecciona «Solicitar bloqueo» en el portal y confirma la solicitud."
            else:
                respuesta = "¿Qué monto y moneda figuran en el cargo? Si tienes la fecha o el descriptor, también me ayudan."
            contexto = respuesta
            if resultado is not None:
                contexto += "\n" + resultado.model_dump_json()
            if guardrail and await bloqueado(guardrail.check_output, mensaje.texto, contexto):
                return {"respuesta": REFUSAL, "resultado": None, "blocked": "output"}
            carrier = {}
            TraceContextTextMapPropagator().inject(carrier)
            await asyncio.to_thread(store.append, particion(clave), {
                "texto": redact_personal_data(mensaje.texto), "respuesta": respuesta,
                "resultado": resultado.model_dump(mode="json") if resultado is not None else None,
                "identificado": identificado, "traceparent": carrier.get("traceparent")})
            return {"respuesta": respuesta, "resultado": resultado}

    return app


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(crear_app(), host="127.0.0.1", port=8010)
