from importlib import import_module
from datetime import datetime, UTC
from uuid import uuid4
from invoice_fakes import FakeInvoices, install


def module(name: str = "services"):
    return import_module(f"additives.stripe-connect.{name}")


def service():
    return module().StatementService


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def account() -> str:
    return f"acct_{uuid4().hex[:16]}"


async def user(name: str = "merchant") -> int:
    from webfluid.core.ext import db
    from webfluid.extensions.security.models import User
    suffix = uuid4().hex[:10]
    async with db.async_executor(model=User) as e:
        return (await e.insert(User(f"{name}{suffix}", f"{name}{suffix}@test.invalid"), True)).id


async def record(account_id: str, uid: int, occurred: str, net: int, tax: int = 0, kind: str = "fee", origin=None,
                 status: str = "taxed", currency: str = "eur", state: str = "final", reason=None, label="Course",
                 reference=None):
    from webfluid.core.ext import db
    models = module("models.fees")
    key = f"{kind}:{uuid4().hex}"
    row = models.FeeRecord(key, account_id, "direct", reference or f"pay_{uuid4().hex[:8]}", currency,
                           abs(net) * 10, "0.1", "exclusive", net, net + tax, tax, kind=kind, state=state, uid=uid,
                           origin_id=origin.id if origin else None, tax_status=status)
    row.label = label
    row.occurred_at = at(occurred).replace(tzinfo=None)
    row.payment_id = 7
    if status == "taxed":
        row.tax_rate, row.tax_country = "19", "DE"
        row.set_breakdown([{"amount": tax, "taxable_amount": net, "percentage": "19", "display_name": "USt.",
                            "tax_type": "vat", "country": "DE", "state": None, "taxability_reason": "standard_rated",
                            "inclusive": False}])
    if reason: row.tax_reason = reason
    if origin is not None: row.reference = origin.reference
    async with db.async_executor(model=models.FeeRecord) as e:
        await e.insert(row, True)
    return row


async def rows(account_id: str) -> list:
    from webfluid.core.ext import db
    from sqlalchemy import select
    models = module("models.fees")
    async with db.async_executor(model=models.FeeRecord) as e:
        return list(await e.exec(select(models.FeeRecord).where(models.FeeRecord.account_id == account_id)
                                 .order_by(models.FeeRecord.id)))


async def statements(account_id: str) -> list:
    from webfluid.core.ext import db
    from sqlalchemy import select
    models = module("models.statements")
    async with db.async_executor(model=models.FeeStatement) as e:
        return list(await e.exec(select(models.FeeStatement).where(models.FeeStatement.account_id == account_id)
                                 .order_by(models.FeeStatement.id)))


async def credit_notes(account_id: str) -> list:
    from webfluid.core.ext import db
    from sqlalchemy import select
    models = module("models.statements")
    async with db.async_executor(model=models.FeeCreditNote) as e:
        return list(await e.exec(select(models.FeeCreditNote).where(models.FeeCreditNote.account_id == account_id)))


def fake_stripe(monkeypatch) -> FakeInvoices:
    from additives.stripe.services import StripeService
    return install(monkeypatch, FakeInvoices(), StripeService.invoices)


def mailbox(monkeypatch) -> list:
    from webfluid.core.ext import mail
    sent = []

    async def asend(**kwargs):
        sent.append(kwargs)

    monkeypatch.setattr(mail, "asend", asend)
    return sent


async def delivered():
    import asyncio
    billing = import_module("additives.compliance.services").BillingService
    while billing.tasks(): await asyncio.gather(*billing.tasks(), return_exceptions=True)
