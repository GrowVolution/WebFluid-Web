from fastapi import HTTPException
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest, pytest_asyncio
from test_partner import _module, accept, clean_terms, hook, quiet, reasons, register


ITEM = {"amount": 50, "currency": "eur", "name": "Package"}


@pytest_asyncio.fixture
async def payments(fluid, monkeypatch):
    connect = _module("events.connect")
    sent = []

    async def request(name, data=None):
        sent.append((name, data))
        return {"id": len(sent), "url": "https://checkout.example"}

    monkeypatch.setattr(connect, "events", SimpleNamespace(request=request))
    owners = {}
    monkeypatch.setattr(connect.PartnerService, "owner", AsyncMock(side_effect=lambda account: owners.get(account)))
    return SimpleNamespace(module=connect, sent=sent, owners=owners)


async def pay(payments, account: str) -> int:
    await payments.module.create_payment({"uid": 1, "account_id": account, "line_items": [dict(ITEM)]})
    name, data = payments.sent[-1]
    assert name == "stripe_payment:create-connected"
    return data["payment_intent_data"]["application_fee_amount"]


async def test_partners_pay_the_tariff_of_their_effective_agreement(client_factory, hook, clean_terms, quiet,
                                                                    payments, monkeypatch):
    from decimal import Decimal
    from webfluid.core.ext import events, mail
    services, config = _module("services"), _module("config")
    partner, fee, connect = services.PartnerService, services.FeeService, services.ConnectService
    _, uid = await register(client_factory, "partnertariff")
    payments.owners["acct_tariff"] = uid
    await accept(uid)
    await reasons()
    assert await pay(payments, "acct_tariff") == 500

    monkeypatch.setattr(fee, "default_rate", Decimal("0.12"))
    assert await reasons() == ["TERMS_ANNOUNCED"]
    assert await pay(payments, "acct_tariff") == 500
    with pytest.raises(HTTPException) as unowned:
        await pay(payments, "acct_unknown")
    assert (unowned.value.status_code, unowned.value.detail) == (409, "PARTNER_OWNER_UNKNOWN")

    transfers = services.TransferService
    created = []

    async def transfer(**payload):
        created.append(payload)
        return SimpleNamespace(to_dict=lambda: {"id": "tr_1", "amount": payload["amount"]})

    import stripe
    monkeypatch.setattr(transfers, "account", AsyncMock(return_value={"account_id": "acct_tariff"}))
    monkeypatch.setattr(connect, "account", AsyncMock(return_value={
        "charges_enabled": True, "payouts_enabled": True, "details_submitted": True}))
    monkeypatch.setattr(stripe.Transfer, "create_async", transfer)
    moved = await transfers.create({"uid": uid, "amount": 50, "currency": "eur", "idempotency_key": "tariff-test-1"})
    assert moved["status"] == "transferred" and created[-1]["metadata"]["wf_fee"] == "500"

    async with partner.background():
        notice = (await partner.view(uid))["relationship"]["notice"]
    sent = []

    async def deliver(*args, **kwargs): sent.append(kwargs.get("to"))

    monkeypatch.setattr(mail, "asend", deliver)
    notices_service = import_module("additives.compliance.services").NoticeService
    async with partner.background():
        assert await notices_service.send(notice["reference"])
        waived = await events.request("compliance_notice:waive", {"reference": notice["reference"], "uid": uid})
        assert waived["resolution"] == "applied"
        assert (await partner.view(uid))["relationship"]["state"] == "accepted"
    assert "partnertariff@example.com" in sent
    assert await pay(payments, "acct_tariff") == 600

    monkeypatch.setattr(fee, "default_rate", Decimal("0.08"))
    assert await pay(payments, "acct_tariff") == 400

    monkeypatch.setattr(fee, "default_rate", Decimal("0.12"))
    monkeypatch.setattr(connect, "charging", config.ChargingMode.DESTINATION)
    with pytest.raises(HTTPException) as refused:
        await pay(payments, "acct_tariff")
    assert (refused.value.status_code, refused.value.detail) == (409, "PARTNER_TERMS_CHANGE_PENDING")
    with pytest.raises(HTTPException) as unowned:
        await pay(payments, "acct_unknown")
    assert (unowned.value.status_code, unowned.value.detail) == (409, "PARTNER_OWNER_UNKNOWN")
