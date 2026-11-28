from unittest.mock import AsyncMock
from uuid import uuid4
import asyncio, pytest


async def paid_payment(fluid) -> tuple[int, int, str]:
    from webfluid.core.ext import db
    from webfluid.extensions.security.models import User
    from additives.stripe.models.stripe import Payment
    suffix = uuid4().hex[:12]
    async with db.async_executor(model=Payment) as e:
        user = await e.insert(User(f"payer{suffix}", f"payer{suffix}@example.com"), True)
        row = await e.insert(Payment(user.id, "Order", 20, "eur"), True)
        return row.id, user.id, user.email


def documents(payment_id: int, uid: int, status: str = "paid", invoice=None) -> dict:
    return {"payment_id": payment_id, "uid": uid, "name": "Order", "status": status, "currency": "eur",
            "amount_total": 2380, "amount_tax": 380, "paid_at": "2026-11-27T10:00:00Z", "issuer": None,
            "customer": {}, "receipt": {"url": f"https://pay.stripe.com/receipts/test/{payment_id}", "number": None,
                                        "pdf": False}, "invoice": invoice, "attachments": []}


@pytest.fixture
def mails(monkeypatch):
    from webfluid.core.ext import mail
    sent = []

    async def send(**kwargs):
        sent.append(kwargs)

    monkeypatch.setattr(mail, "asend", send)
    return sent


async def settled():
    from additives.compliance.services import BillingService
    while BillingService.tasks(): await asyncio.gather(*BillingService.tasks(), return_exceptions=True)


async def test_a_paid_payment_hands_one_receipt_to_compliance(fluid, monkeypatch, mails):
    from webfluid.core.ext import events
    from additives.stripe.services import PaymentDocumentService, PaymentReceiptService
    payment_id, uid, email = await paid_payment(fluid)
    monkeypatch.setattr(PaymentDocumentService, "collect", AsyncMock(return_value=documents(payment_id, uid)))
    request = {"payment_id": payment_id, "additive": "shop", "locale": "de", "page": "https://shop.example/orders"}
    first, again = await asyncio.gather(events.request("stripe_payment:receipt", request),
                                        events.request("stripe_payment:receipt", request))
    assert first["reference"] == again["reference"] == PaymentReceiptService.reference(payment_id)
    assert first["kind"] == "receipt" and first["category"] == "billing"
    assert first["subject"]["billing"]["document"]["url"].startswith("https://pay.stripe.com/receipts/")
    await settled()
    sent = [item for item in mails if item["to"] == email]
    assert len(sent) == 1 and "23,80" in sent[0]["body"]["plain"]
    assert f"Beleg ansehen: https://pay.stripe.com/receipts/test/{payment_id}" in sent[0]["body"]["plain"]
    assert "Im Kundenbereich öffnen: https://shop.example/orders" in sent[0]["body"]["plain"]


async def test_an_invoice_payment_sends_the_invoice_and_unpaid_ones_nothing(fluid, monkeypatch, mails):
    from additives.stripe.services import PaymentDocumentService, PaymentReceiptService
    payment_id, uid, email = await paid_payment(fluid)
    invoice = {"id": "in_test1", "number": "INV-1", "url": "https://invoice.stripe.com/i/acct/in_test1",
               "pdf": False, "pdf_url": "https://pay.stripe.com/invoice/acct/in_test1/pdf"}
    monkeypatch.setattr(PaymentDocumentService, "collect",
                        AsyncMock(return_value=documents(payment_id, uid, invoice=invoice)))
    view = await PaymentReceiptService.send({"payment_id": payment_id})
    assert view["kind"] == "invoice" and view["subject"]["billing"]["document"]["number"] == "INV-1"
    await settled()
    plain = [item for item in mails if item["to"] == email][0]["body"]["plain"]
    assert "Rechnung ansehen: https://invoice.stripe.com/i/acct/in_test1" in plain or \
        "View invoice: https://invoice.stripe.com/i/acct/in_test1" in plain
    other, uid, _ = await paid_payment(fluid)
    monkeypatch.setattr(PaymentDocumentService, "collect", AsyncMock(return_value=documents(other, uid, "open")))
    with pytest.raises(Exception) as refused:
        await PaymentReceiptService.send({"payment_id": other})
    assert getattr(refused.value, "status_code", None) == 409
    with pytest.raises(Exception) as invalid:
        await PaymentReceiptService.send({"payment_id": True})
    assert getattr(invalid.value, "status_code", None) == 422
