"""MCP local de consumos ficticios. Arranque: uv run python proyecto_final/mcp_io.py"""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_headers
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field, TypeAdapter


class Movimiento(BaseModel):
    id: str
    fecha: date
    monto: Annotated[Decimal, Field(gt=0, decimal_places=2)]
    moneda: str
    descriptor: str
    comercio: str | None


class Cliente(BaseModel):
    nombre: str
    tarjeta: str
    ultimos_cuatro: Annotated[str, Field(pattern=r"^\d{4}$")]
    movimientos: list[Movimiento]


class Resultado(BaseModel):
    estado: str
    coincidencias: list[Movimiento]
    anteriores_del_comercio: list[Movimiento] = Field(default_factory=list)


def cargar_clientes() -> dict[str, Cliente]:
    ruta = Path(__file__).with_name("clientes_demo.json")
    return TypeAdapter(dict[str, Cliente]).validate_python(json.loads(ruta.read_text(encoding="utf-8")))


def crear_servidor() -> FastMCP:
    clientes = cargar_clientes()
    servidor = FastMCP("Consumos iO · demo local")

    @servidor.tool(annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False))
    def buscar_consumo(
        monto: Annotated[Decimal, Field(gt=0, decimal_places=2)],
        moneda: str = "PEN",
        fecha: date | None = None,
        descripcion: str | None = None,
    ) -> Resultado:
        """Busca por importe positivo y moneda del cargo. Ante varias coincidencias pide fecha o descriptor.
        Una coincidencia única incluye operaciones anteriores del mismo comercio para que el cliente pueda comparar.
        """
        cliente = clientes.get(get_http_headers().get("x-demo-cliente", ""))
        if cliente is None:
            raise ToolError("La sesión de demostración requiere un cliente registrado.")
        texto = (descripcion or "").strip().casefold()
        encontrados = sorted(
            (m for m in cliente.movimientos
             if m.monto == monto and m.moneda == moneda.strip().upper()
             and (fecha is None or m.fecha == fecha)
             and (texto in m.descriptor.casefold() or texto in (m.comercio or "").casefold())),
            key=lambda m: m.fecha, reverse=True,
        )
        if not encontrados:
            return Resultado(estado="sin_coincidencias", coincidencias=[])
        if len(encontrados) > 1:
            return Resultado(estado="requiere_aclaracion", coincidencias=encontrados)
        actual = encontrados[0]
        anteriores = sorted(
            (m for m in cliente.movimientos if actual.comercio and m.comercio == actual.comercio and m.fecha < actual.fecha),
            key=lambda m: m.fecha, reverse=True,
        )
        return Resultado(estado="identificado", coincidencias=encontrados, anteriores_del_comercio=anteriores)

    return servidor


if __name__ == "__main__":
    crear_servidor().run(transport="http", host="127.0.0.1", port=8210, path="/mcp")
