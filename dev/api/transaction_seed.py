"""Historial ficticio del Banco Demo, de mayo a octubre de 2026."""

from collections.abc import Iterator
from datetime import date

from agent.infrastructure.bank.demo_cards import CARDS
from agent.infrastructure.bank.models import Card, TransactionDetails


def _movement(
    transaction_id: str, operation_number: str, day: date, description: str, amount: float,
    statement_code: str, merchant: str | None, category: str, *,
    card: Card | None = None, channel: str = "ecommerce", currency: str = "PEN", service: str | None = None,
) -> TransactionDetails:
    return TransactionDetails(
        id=transaction_id, operation_number=operation_number, date=day, description=description,
        amount=amount, currency=currency, card_id=card.id if card else None, channel=channel,
        statement_code=statement_code, merchant=merchant, service=service, category=category,
        card_last4=card.last4 if card else None,
    )


def demo_transactions() -> Iterator[tuple[str, TransactionDetails]]:
    lucia, mateo, valentina = CARDS
    # Se conservan los identificadores y valores de los casos del curso.
    for transaction_id in ("TRX-3001", "TRX-3002"):
        yield lucia.customer_id, _movement(
            transaction_id, f"OP-{transaction_id[4:]}", date(2026, 10, 20), "SUPERMERCADO DEMO SAN ISIDRO", -186.40,
            "SUP*SANISIDRO", "Supermercado Demo San Isidro", "supermercado", card=lucia, channel="pos",
        )
    yield lucia.customer_id, _movement(
        "TRX-3003", "OP-3003", date(2026, 10, 18), "RETIRO CAJERO OTRO BANCO", -200,
        "ATM*OTRO", None, "retiro", channel="atm",
    )
    yield lucia.customer_id, _movement(
        "TRX-3004", "OP-3004", date(2026, 10, 15), "ABONO DE HABERES", 3500,
        "ABONO*HABERES", None, "abono", channel="transfer",
    )
    yield mateo.customer_id, _movement(
        "TRX-3101", "OP-3101", date(2026, 10, 22), "COMPRA ONLINE TIENDA DESCONOCIDA", -1450,
        "EC*3101", None, "compra en línea", card=mateo, currency="USD",
    )
    yield mateo.customer_id, _movement(
        "TRX-3102", "OP-3102", date(2026, 10, 21), "RESTAURANTE DEMO MIRAFLORES", -98,
        "REST*MIRAFLORES", "Restaurante Demo Miraflores", "restaurante", card=mateo, channel="pos",
    )
    yield valentina.customer_id, _movement(
        "TRX-3201", "OP-3201", date(2026, 10, 19), "TRANSFERENCIA INTERBANCARIA", -2500,
        "TRF*INTERBANCARIA", None, "transferencia", channel="transfer",
    )

    purchases = (
        ("FARMA*DEMO", "Farmacia Demo", "farmacia", "pos"),
        ("LIB*CENTRO", "Librería Centro", "librería", "pos"),
        ("CAFE*DEMO", "Café Demo", "restaurante", "pos"),
        ("MOV*URBANO", "Movilidad Urbana", "transporte", "ecommerce"),
        ("PAGO*ENERGIA", "Energía Demo", "servicios", "ecommerce"),
        ("PAN*PUEBLO", "Panadería del Pueblo", "alimentos", "pos"),
        ("CINE*DEMO", "Cine Demo", "entretenimiento", "ecommerce"),
        ("MERC*CENTRAL", "Mercado Central Demo", "supermercado", "pos"),
    )
    for month in range(5, 11):
        yield lucia.customer_id, _movement(
            f"TRX-{5000 + month}", f"OP-{781235 + month}", date(2026, month, 15), "GOOGLE *YouTubePremium", -24.90,
            "GOOG*YT", "Google", "entretenimiento", card=lucia, service="YouTube Premium",
        )
        for index, card in enumerate(CARDS):
            batch = 1000 * (index + 1) + month * 10
            reference = f"TRX-{6000 + batch}", f"OP-{800000 + batch}", date(2026, month, 8)
            if card == valentina:
                yield card.customer_id, _movement(
                    *reference, "PLATAFORMA DEMO *DIGITAL", -16.50, "PLAT*DIGITAL", "Plataforma Demo",
                    "servicios digitales", card=card,
                )
            else:
                spotify_amount = -18.90 if month < 8 else -21.90
                yield card.customer_id, _movement(
                    *reference, "SPOTIFY *PREMIUM", spotify_amount, "SPOT*PREM", "Spotify", "entretenimiento",
                    card=card, service="Spotify Premium",
                )
            for slot in range(1, 8):
                code, merchant, category, channel = purchases[(month + index + slot) % len(purchases)]
                amount = -24.90 if merchant == "Café Demo" else -(799 + 157 * slot + 89 * month + 117 * index) / 100
                yield card.customer_id, _movement(
                    f"TRX-{6000 + batch + slot}", f"OP-{800000 + batch + slot}",
                    date(2026, month, 2 * slot + (month + index + slot) % 5), merchant.upper(), amount,
                    code, merchant, category, card=card, channel=channel,
                )
