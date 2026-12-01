from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock
import json
from test_sell_gate import (
    DRIVER, SHOP, _module, accept, forget, hook, legacy, market, register, role_required, state,
)


async def terminate(uid: int, role, monkeypatch) -> dict:
    from webfluid.core.ext import events, mail
    partner = _module("services").PartnerService
    monkeypatch.setattr(mail, "asend", AsyncMock(return_value=None))
    notices = import_module("additives.compliance.services").NoticeService
    async with partner.background():
        ended = await events.request("stripe-connect_partner:terminate", {
            "uid": uid, "role": role, "grounds": "Wiederholte Verstöße", "facts": "Drei bestätigte Beschwerden.",
            "exception": "repeated_infringement"})
        assert ended["status"] == "terminating"
        assert await notices.send(f"compliance:termination:{ended['agreement']}")
    return ended


async def test_new_sales_stop_while_the_relationship_blocks_new_orders(client_factory, hook, market, monkeypatch):
    import stripe
    services = _module("services")
    client, uid = await register(client_factory, "sellgate")
    market.seller(uid, "acct_gate")
    sell = {"uid": uid, "account_type": "individual"}

    assert (await state(uid))["state"] == "required"
    assert await market.module.can_sell(sell) is False
    assert await market.refused("acct_gate") == (409, "PARTNER_ORDERS_BLOCKED")

    assert (await accept(uid))["status"] == "effective"
    assert await market.module.can_sell(sell) is True
    paid = await market.pay("acct_gate")
    assert paid["payment_intent_data"]["application_fee_amount"] > 0
    assert await market.module.can_sell({**sell, "role": "courier"}) is False
    assert await market.refused("acct_gate", "courier") == (404, "PARTNER_ROLE_UNKNOWN")

    from webfluid.core.ext import db, events, mail
    from sqlalchemy import select
    from datetime import datetime, timedelta, UTC
    compliance = import_module("additives.compliance.services")
    agreement = import_module("additives.compliance.models").Agreement
    monkeypatch.setattr(mail, "asend", AsyncMock(return_value=None))
    partner = services.PartnerService
    async with partner.background():
        ended = await events.request("stripe-connect_partner:terminate", {
            "uid": uid, "grounds": "Ordentliche Kündigung", "facts": "Der Betreiber stellt das Angebot ein."})
        assert ended["status"] == "terminating"
        assert await compliance.NoticeService.send(f"compliance:termination:{ended['agreement']}")
    ending = await state(uid)
    assert ending["state"] == "terminating" and ending["agreement"]["ended_at"]
    assert await market.module.can_sell(sell) is True
    await market.pay("acct_gate")

    declaration = import_module("additives.compliance.models").Declaration
    async with db.async_executor(model=agreement) as e:
        row = (await e.exec(select(agreement).where(agreement.token == ended["agreement"]))).first()
        row.ended_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1)
        issued = (await e.exec(select(declaration).where(declaration.agreement == ended["agreement"]))).first()
        issued.effective_at = row.ended_at
    async with partner.background():
        await compliance.RelationshipService.apply_due()
    terminated = await state(uid)
    assert (terminated["state"], terminated["blocks_new_orders"]) == ("terminated", True)
    assert await market.module.can_sell(sell) is False
    assert await market.refused("acct_gate") == (409, "PARTNER_ORDERS_BLOCKED")

    forwarded = len(market.sent)
    await market.module.refund_request({"uid": 1, "payment_id": 5, "reason": "withdrawal"})
    await market.module.refund_execute({"payment_id": 5})
    await market.module.refund_status({"payment_id": 5})
    assert [name for name, _ in market.sent[forwarded:]] == [
        "stripe_refund:request", "stripe_refund:execute", "stripe_refund:status"]

    transfers, connect = services.TransferService, services.ConnectService
    monkeypatch.setattr(connect, "account", AsyncMock(return_value={
        "charges_enabled": True, "payouts_enabled": True, "details_submitted": True}))

    async def transfer(**payload):
        return SimpleNamespace(to_dict=lambda: {"id": "tr_gate", "amount": payload["amount"]})

    monkeypatch.setattr(stripe.Transfer, "create_async", transfer)
    destination = _module("config").ChargingMode.DESTINATION
    await services.AccountModeService.enrolled(uid, "individual", "acct_gate", connect.configuration(destination),
                                               {"merchant": destination})
    moved = await transfers.create({"uid": uid, "amount": 50, "currency": "eur", "idempotency_key": "sell-gate-1"})
    assert moved["status"] == "transferred" and moved["account_id"] == "acct_gate"

    monkeypatch.setattr(connect, "balance", AsyncMock(return_value={
        "available": [{"amount": 4500, "currency": "eur"}], "pending": []}))
    monkeypatch.setattr(connect, "payouts", AsyncMock(return_value=[{"id": "po_1", "amount": 4500,
                                                                       "currency": "eur", "status": "paid"}]))
    earnings = await client.get("/connect/api/v1/earnings")
    assert earnings.status_code == 200 and earnings.json()["available"] == [{"amount": 45.0, "currency": "eur"}]
    payouts = await client.get("/connect/api/v1/payouts")
    assert payouts.status_code == 200 and payouts.json()[0]["id"] == "po_1"

    view = (await client.get("/connect/api/v1/partner")).json()
    assert view["relationship"]["state"] == "terminated" and not view["enrollable"]
    assert view["relationship"]["agreement"]["agreement"] == ended["agreement"]
    listed = (await client.get("/compliance/api/v1/agreements?additive=stripe-connect")).json()
    assert ended["agreement"] in [item["agreement"] for item in listed["agreements"]]
    document = await client.get(f"/compliance/api/v1/agreements/{ended['agreement']}")
    assert document.status_code == 200, document.text
    assert "Plattformentgelt" in document.json()["document"]["markdown"]


async def test_a_terminated_legacy_merchant_stops_selling_while_its_import_is_unfinished(
        client_factory, hook, market, monkeypatch):
    services = _module("services")
    _, uid = await register(client_factory, "sellgatelegacyend")
    market.seller(uid, "acct_legacy_end")
    sell = {"uid": uid, "account_type": "individual"}

    try:
        await legacy(uid, "failed", "AGREEMENT_IMPORT_FAILED")
        assert await market.module.can_sell(sell) is True
        assert (await accept(uid))["status"] == "effective"
        await terminate(uid, None, monkeypatch)
        ended = await state(uid)
        assert (ended["state"], ended["blocks_new_orders"]) == ("terminated", True)
        assert ended["agreement"]["agreement"]
        assert await services.LegacyService.awaiting(uid) is True
        assert await market.module.can_sell(sell) is False
        assert await market.refused("acct_legacy_end") == (409, "PARTNER_ORDERS_BLOCKED")
        assert await market.module.can_sell({**sell, "role": "merchant"}) is False
        assert await market.refused("acct_legacy_end", "merchant") == (409, "PARTNER_ORDERS_BLOCKED")
        await legacy(uid, "pending", "AGREEMENT_IMPORT_UNAVAILABLE")
        assert await services.LegacyService.awaiting(uid) is True
        assert await market.module.can_sell(sell) is False
        assert await market.refused("acct_legacy_end") == (409, "PARTNER_ORDERS_BLOCKED")

        from webfluid.core.ext import events
        async with services.PartnerService.background():
            await events.request("compliance_relationship:readmit", {
                "agreement": ended["agreement"]["agreement"], "additive": "stripe-connect",
                "reason": "Einspruch erfolgreich"})
        readmitted = await state(uid)
        assert (readmitted["state"], readmitted["agreement"]["agreement"]) == ("required",
                                                                               ended["agreement"]["agreement"])
        assert await market.module.can_sell(sell) is False
        assert await market.refused("acct_legacy_end") == (409, "PARTNER_ORDERS_BLOCKED")
    finally:
        await forget(uid)


async def test_a_legacy_merchant_consent_opens_only_the_merchant_role(client_factory, hook, market, monkeypatch):
    services = _module("services")
    hook["driver"], hook["merchant"] = DRIVER, SHOP
    _, uid = await register(client_factory, "sellgatelegacyroles")
    market.seller(uid, "acct_legacy_roles")
    sell = {"uid": uid, "account_type": "individual"}

    try:
        await legacy(uid, "pending", "PARTNER_ROLE_AMBIGUOUS")
        assert await services.PartnerService.legacy_target() == "merchant"
        assert await services.LegacyService.awaiting(uid) is True
        assert (await state(uid, "driver"))["state"] == "required"
        assert (await state(uid, "merchant"))["state"] == "required"
        assert await market.module.can_sell({**sell, "role": "driver"}) is False
        assert await market.refused("acct_legacy_roles", "driver") == (409, "PARTNER_ORDERS_BLOCKED")
        assert await market.module.can_sell({**sell, "role": "merchant"}) is True
        await market.pay("acct_legacy_roles", "merchant")
        assert await role_required(market.module.can_sell(sell))
        assert await market.refused("acct_legacy_roles") == (422, "PARTNER_ROLE_REQUIRED")

        assert (await accept(uid, "driver"))["role"] == "driver"
        assert await market.module.can_sell({**sell, "role": "driver"}) is True
        await terminate(uid, "driver", monkeypatch)
        assert (await state(uid, "driver"))["state"] == "terminated"
        assert await market.module.can_sell({**sell, "role": "driver"}) is False
        assert await market.refused("acct_legacy_roles", "driver") == (409, "PARTNER_ORDERS_BLOCKED")
        assert await market.module.can_sell({**sell, "role": "merchant"}) is True

        hook["merchant"] = {**SHOP, "role": "seller"}
        assert await services.PartnerService.legacy_target() is None
        assert await market.module.can_sell({**sell, "role": "seller"}) is False
        assert await market.refused("acct_legacy_roles", "seller") == (409, "PARTNER_ORDERS_BLOCKED")
        assert await role_required(market.module.can_sell(sell))
        assert await market.refused("acct_legacy_roles") == (422, "PARTNER_ROLE_REQUIRED")
    finally:
        await forget(uid)


async def test_a_second_role_has_its_own_relationship_and_restricting_it_spares_the_merchant(
        client_factory, hook, market, monkeypatch):
    from webfluid.core.ext import events
    partner = _module("services").PartnerService
    hook["driver"], hook["merchant"] = DRIVER, SHOP
    client, uid = await register(client_factory, "sellgateroles")
    market.seller(uid, "acct_roles")
    sell = {"uid": uid, "account_type": "individual"}

    driver = (await client.get("/connect/api/v1/partner?role=driver")).json()
    assert (driver["role"], driver["service"], driver["mor"]) == ("driver", "carriage", "platform")
    assert [item["role"] for item in driver["roles"]] == ["driver", "merchant"]
    assert driver["relationship"]["state"] == "required"
    assert await role_required(market.module.can_sell(sell))
    assert await market.refused("acct_roles") == (422, "PARTNER_ROLE_REQUIRED")
    assert await market.module.can_sell({**sell, "role": "merchant"}) is False
    assert await market.refused("acct_roles", "merchant") == (409, "PARTNER_ORDERS_BLOCKED")

    merchant = await accept(uid, "merchant")
    assert merchant["role"] == "merchant"
    assert (await state(uid, "driver"))["state"] == "required"
    assert await market.module.can_sell({**sell, "role": "driver"}) is False
    assert await market.refused("acct_roles", "driver") == (409, "PARTNER_ORDERS_BLOCKED")
    assert await market.module.can_sell({**sell, "role": "merchant"}) is True
    await market.pay("acct_roles", "merchant")

    carrier = await accept(uid, "driver")
    assert carrier["role"] == "driver" and carrier["agreement"] != merchant["agreement"]
    async with partner.background():
        restricted = await events.request("stripe-connect_partner:restrict", {
            "uid": uid, "role": "driver", "grounds": "Prüfung einer Beschwerde",
            "facts": "Eine Kundin meldete eine beschädigte Sendung.", "scope": "new_orders"})
    assert restricted["notice"].startswith("compliance:restriction:")
    assert restricted["agreement"] == carrier["agreement"]
    driver_state, merchant_state = await state(uid, "driver"), await state(uid, "merchant")
    assert [item["reference"] for item in driver_state["restrictions"]] == [restricted["notice"]]
    assert driver_state["agreement"]["agreement"] == carrier["agreement"]
    assert (merchant_state["state"], merchant_state["restrictions"]) == ("accepted", [])
    assert merchant_state["agreement"]["agreement"] == merchant["agreement"]

    await terminate(uid, "driver", monkeypatch)
    assert (await state(uid, "driver"))["state"] == "terminated"
    merchant_state = await state(uid, "merchant")
    assert (merchant_state["state"], merchant_state["blocks_new_orders"]) == ("accepted", False)
    assert merchant_state["agreement"]["agreement"] == merchant["agreement"]
    assert await market.module.can_sell({**sell, "role": "driver"}) is False
    assert await market.refused("acct_roles", "driver") == (409, "PARTNER_ORDERS_BLOCKED")
    assert await market.module.can_sell({**sell, "role": "merchant"}) is True
    assert await role_required(market.module.can_sell(sell))
    await market.pay("acct_roles", "merchant")
    assert await market.refused("acct_roles") == (422, "PARTNER_ROLE_REQUIRED")

    overview = (await client.get("/connect/api/v1/account")).json()["partner"]
    assert overview["role"] is None and not overview["enrollable"]
    assert overview["relationships"]["driver"]["state"] == "terminated"
    assert overview["relationships"]["merchant"]["state"] == "accepted"
    assert overview["relationships"]["merchant"]["agreement"] == merchant["agreement"]


async def test_an_unavailable_offer_or_a_failed_lookup_follows_the_standing(client_factory, hook, market, monkeypatch,
                                                                             tmp_path):
    services = _module("services")
    templates = import_module("additives.compliance.services").TemplateService
    _, member = await register(client_factory, "sellgatemember")
    _, newcomer = await register(client_factory, "sellgatenewcomer")
    _, banned = await register(client_factory, "sellgatebanned")
    for uid, account in ((member, "acct_member"), (newcomer, "acct_newcomer"), (banned, "acct_banned")):
        market.seller(uid, account)
    assert (await accept(member))["status"] == "effective"
    assert (await accept(banned))["status"] == "effective"
    await terminate(banned, None, monkeypatch)
    monkeypatch.setattr(templates, "root", tmp_path / "none")
    monkeypatch.setattr(templates, "extra", None)

    continuing = await state(member)
    assert (continuing["state"], continuing["blocks_new_orders"]) == ("unavailable", False)
    assert continuing["reasons"] == ["TEMPLATE_MISSING"] and continuing["agreement"]["status"] == "effective"
    assert await market.module.can_sell({"uid": member, "account_type": "individual"}) is True
    await market.pay("acct_member")
    fresh = await state(newcomer)
    assert (fresh["state"], fresh["blocks_new_orders"], fresh["agreement"]) == ("unavailable", True, None)
    assert await market.module.can_sell({"uid": newcomer, "account_type": "individual"}) is False
    assert await market.refused("acct_newcomer") == (409, "PARTNER_ORDERS_BLOCKED")
    ended = await state(banned)
    assert (ended["state"], ended["blocks_new_orders"]) == ("unavailable", True)
    assert ended["agreement"]["status"] == "terminated"
    assert await market.module.can_sell({"uid": banned, "account_type": "individual"}) is False
    assert await market.refused("acct_banned") == (409, "PARTNER_ORDERS_BLOCKED")

    partner, original = services.PartnerService, services.PartnerService._ask

    async def failing(name, data=None):
        if name == partner.STATE: raise RuntimeError("compliance is down")
        return await original(name, data)

    monkeypatch.setattr(partner, "_ask", failing)
    assert await market.module.can_sell({"uid": member, "account_type": "individual"}) is False
    assert await market.refused("acct_member") == (409, "PARTNER_ORDERS_BLOCKED")
    async with partner.background():
        assert await partner.standings(member) == [{"role": "merchant", "state": None, "agreement": None,
                                                    "blocks": True}]


async def test_the_partner_view_shows_a_withdrawal_and_an_immediate_termination(client_factory, hook, market,
                                                                                 monkeypatch):
    from webfluid.core.ext import events, mail
    compliance = import_module("additives.compliance.services")
    partner = _module("services").PartnerService
    monkeypatch.setattr(mail, "asend", AsyncMock(return_value=None))
    client, uid = await register(client_factory, "sellgateending")
    market.seller(uid, "acct_ending")
    sell = {"uid": uid, "account_type": "individual"}
    token = (await accept(uid))["agreement"]
    assert (await client.get("/connect/api/v1/partner")).json()["ending"] is None

    async with partner.background():
        declared = await compliance.WithdrawalService.declare({
            "agreement": token, "uid": uid, "additive": "stripe-connect", "legacy": True, "channel": "email",
            "name": "Händler Ende", "email": "sellgateending@example.com"})
        decided = await events.request("compliance_withdrawal:decide", {
            "withdrawal": declared["reference"], "additive": "stripe-connect", "decision": "accepted",
            "actor": "admin:1"})
    view = (await client.get("/connect/api/v1/partner")).json()
    assert view["relationship"]["state"] == "required" and view["relationship"]["agreement"]["status"] == "withdrawn"
    assert view["ending"] == {"status": "withdrawn", "at": decided["decided_at"], "immediate": False,
                              "replaces": False}
    assert view["relationship"]["offer"]["available"] and not view["enrollable"]
    assert await market.module.can_sell(sell) is False
    assert await market.refused("acct_ending") == (409, "PARTNER_ORDERS_BLOCKED")
    overview = (await client.get("/connect/api/v1/account")).json()["partner"]["relationships"]["merchant"]
    assert (overview["state"], overview["agreement"], overview["blocks_new_orders"]) == ("required", token, True)

    renewed = (await accept(uid))["agreement"]
    assert renewed != token and await market.module.can_sell(sell) is True
    async with partner.background():
        await events.request("stripe-connect_partner:terminate", {
            "uid": uid, "grounds": "Neuausrichtung", "facts": "Das Partnerprogramm endet."})
        immediate = await events.request("stripe-connect_partner:terminate", {
            "uid": uid, "grounds": "Betrug", "facts": "Gefälschte Bestellungen.",
            "exception": "repeated_infringement"})
    assert (immediate["agreement"], immediate["status"], immediate["ended_at"]) == (renewed, "terminating", None)
    view = (await client.get("/connect/api/v1/partner")).json()
    assert view["relationship"]["state"] == "terminating"
    assert view["ending"] == {"status": "terminating", "at": None, "immediate": True, "replaces": True}
    assert await market.module.can_sell(sell) is True

    async with partner.background():
        assert await compliance.NoticeService.send(json.loads(immediate["end_reason"])["notice"])
    view = (await client.get("/connect/api/v1/partner")).json()
    ended_at = view["relationship"]["agreement"]["ended_at"]
    assert view["relationship"]["state"] == "terminated" and ended_at
    assert view["ending"] == {"status": "terminated", "at": ended_at, "immediate": True, "replaces": True}
    assert await market.module.can_sell(sell) is False
    assert await market.refused("acct_ending") == (409, "PARTNER_ORDERS_BLOCKED")
