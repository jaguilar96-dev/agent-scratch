from agent.infrastructure.bank.models import Card, CardStatus

CARDS = [
    Card(id="CRD-2001", customer_id="CUS-1001", product="Visa Clásica", last4="4417", status=CardStatus.ACTIVE, currency="PEN"),
    Card(id="CRD-2002", customer_id="CUS-1002", product="Visa Platinum", last4="9083", status=CardStatus.ACTIVE, currency="PEN"),
    Card(id="CRD-2003", customer_id="CUS-1003", product="Mastercard Black", last4="6625", status=CardStatus.ACTIVE, currency="PEN"),
]
