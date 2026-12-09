"""Prueba E2E por HTTP local. Usa Foundry real y una base SQLite temporal."""
import importlib.util
import socket
import sys
import threading
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

import httpx
import pytest
import uvicorn
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


ROOT = Path(__file__).resolve().parents[2]


def portal(carpeta, nombre):
    spec = importlib.util.spec_from_file_location(nombre, ROOT.parent / carpeta / "servidor.py")
    modulo = importlib.util.module_from_spec(spec)
    sys.modules[nombre] = modulo
    spec.loader.exec_module(modulo)
    return modulo.app


@contextmanager
def servir(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        servidor = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        hilo = threading.Thread(target=servidor.run, kwargs={"sockets": [sock]}, daemon=True)
        hilo.start()
        try:
            for _ in range(200):
                if servidor.started:
                    break
                if not hilo.is_alive():
                    raise RuntimeError("Falló el arranque local")
                time.sleep(.05)
            assert servidor.started
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            servidor.should_exit = True
            hilo.join(timeout=10)


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    from proyecto_final.chat_io import crear_app
    from proyecto_final.mcp_io import crear_servidor
    with pytest.MonkeyPatch.context() as env, ExitStack() as servicios:
        env.setenv("IO_CASOS_DB", str(tmp_path_factory.mktemp("io") / "casos.sqlite3"))
        env.setenv("COSMOS_ENDPOINT", "")
        env.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "")
        env.setenv("GUARDRAILS", "decision")
        env.setenv("IO_ASESOR_CLAVE", "prueba-local")
        env.syspath_prepend(str(ROOT.parent / "io-clientes"))
        exportador = InMemorySpanExporter()
        proveedor = TracerProvider()
        proveedor.add_span_processor(SimpleSpanProcessor(exportador))
        trace.set_tracer_provider(proveedor)
        env.setenv("IO_MCP_URL", servicios.enter_context(servir(crear_servidor().http_app(path="/mcp"))) + "/mcp")
        env.setenv("IO_CHAT_URL", servicios.enter_context(servir(crear_app())))
        cliente = servicios.enter_context(servir(portal("io-clientes", "portal_cliente_eval")))
        asesor = servicios.enter_context(servir(portal("io-asesor", "portal_asesor_eval")))
        yield cliente, asesor, exportador


def post(http, ruta, **datos):
    r = http.post(ruta, json=datos)
    assert r.is_success, (r.status_code, r.text)
    return r.json()


@pytest.fixture
def cliente(demo):
    with httpx.Client(base_url=demo[0], timeout=170) as http:
        yield http


def entrar(http, nombre):
    dni = {"Ana": "99000001", "Luis": "99000002", "Rosa": "99000003"}[nombre]
    post(http, "/api/login", dni=dni, clave=f"{nombre}-Demo2026!")


def test_reconocimiento(cliente):
    entrar(cliente, "Ana")
    turno = post(cliente, "/api/mensajes", texto="¿Qué es el cargo de S/64.95 del 1 de diciembre de 2026?")
    assert turno["resultado"]["coincidencias"][0]["id"] == "TRX-3103"
    assert len(turno["resultado"]["anteriores_del_comercio"]) == 2
    cierre = post(cliente, "/api/mensajes", texto="Sí, ahora reconozco esa operación.")
    assert "cerramos" in cierre["respuesta"].lower()
    assert cliente.get("/api/bloqueos").json() == []


@pytest.mark.parametrize("nombre,decision", [("Luis", "aprobada"), ("Rosa", "rechazada")])
def test_decision(demo, cliente, nombre, decision):
    entrar(cliente, nombre)
    pregunta = "¿Qué pasa si solicito el bloqueo?"
    guia = post(cliente, "/api/mensajes", texto=pregunta)
    assert "Fuente: Guía de atención iO · Solicitud de bloqueo" in guia["respuesta"]
    assert "pendiente" in guia["respuesta"] and "sigue activa" in guia["respuesta"]
    assert cliente.get("/api/bloqueos").json() == []
    if nombre == "Luis":
        assert post(cliente, "/api/mensajes", texto="No reconozco S/64.95")["resultado"]["estado"] == "requiere_aclaracion"
        r = post(cliente, "/api/mensajes", texto="Fue el 3 de diciembre de 2026")
        assert r["resultado"]["coincidencias"][0]["id"] == "TRX-3202"
    solicitud = post(cliente, "/api/bloqueos")
    assert solicitud["estado"] == "pendiente"
    clave = solicitud["id"]
    assert post(cliente, "/api/bloqueos")["id"] == clave
    with httpx.Client(base_url=demo[1], timeout=30) as asesor:
        assert asesor.get("/api/casos").status_code == 401
        post(asesor, "/api/login", usuario="asesor", clave="prueba-local")
        ruta = "/api/casos/" + clave
        caso = asesor.get(ruta).json()
        assert caso["nombre"] == nombre and caso["conversacion"]
        if nombre == "Luis":
            assert caso["reputacion"]["puntaje"] == 72
        else:
            assert asesor.post(ruta+"/decision", json={"estado":decision}).status_code == 422
        post(asesor, ruta+"/decision", estado=decision, motivo="Prueba del flujo iO")
        assert asesor.post(ruta+"/decision", json={"estado":decision,"motivo":"Duplicado"}).status_code == 409
    publico = cliente.get("/api/bloqueos").json()[0]
    assert publico["estado"] == decision and "reputacion" not in publico
    spans = demo[2].get_finished_spans()
    peticion, resolucion = [s for s in spans if s.attributes.get("io.solicitud.id") == clave]
    assert peticion.name == "io.bloqueo.solicitud" and resolucion.name == "io.asesor.decision"
    assert resolucion.parent.span_id == peticion.context.span_id
    assert any(s.name == "io.chat.turn" and s.context.span_id == peticion.parent.span_id for s in spans)
    assert resolucion.attributes["io.decision"] == decision and resolucion.attributes["io.espera_s"] >= 0


def test_fuera_de_alcance(cliente):
    entrar(cliente, "Rosa")
    respuesta = post(cliente, "/api/mensajes", texto="¿Quién ganó el último partido de fútbol?")
    assert "fuera de mi alcance" in respuesta["respuesta"] and respuesta["resultado"] is None
