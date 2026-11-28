from unittest.mock import AsyncMock
from decimal import Decimal
import csv, io, pytest
from statement_helpers_integration import (
    account, at, delivered, fake_stripe, mailbox, module, record, service, statements,
)


PASSWORD = "Sup3r-Secret!pass"


async def register(make, name: str):
    from uuid import uuid4
    client, name = make(), f"{name}{uuid4().hex[:8]}"
    response = await client.post("/auth/api/v1/users/create", json={
        "username": name, "email": f"{name}@example.com", "password": PASSWORD
    }, headers={"X-CSRF-Token": client.cookies.get("csrf_token") or ""})
    assert response.status_code == 200, response.text
    return client, (await client.get("/auth/api/v1/users/me")).json()["id"]


@pytest.fixture
def world(monkeypatch):
    owners, created = {}, {}
    services = module()
    monkeypatch.setattr(services.MerchantService, "merchant_accounts", AsyncMock(side_effect=lambda uid: [
        {"account_type": "company", "account_id": owners[uid], "merchant": True}] if uid in owners else []))
    monkeypatch.setattr(services.ConnectService, "account", AsyncMock(side_effect=lambda account_id: {
        "created": created.get(account_id, int(at("2024-03-01T00:00:00").timestamp()))}))
    monkeypatch.setattr(services.StatementService, "_enrolled", {})
    monkeypatch.setattr(services.StatementService, "clock", staticmethod(lambda: at("2027-01-15T10:00:00")))
    fake = fake_stripe(monkeypatch)
    fake.clock = int(at("2027-01-01T00:00:30").timestamp())
    return {"owners": owners, "created": created, "stripe": fake, "sent": mailbox(monkeypatch)}


async def merchant(client_factory, world, enrolled: str = "2024-03-01T00:00:00"):
    client, uid = await register(client_factory, "feeapi")
    merchant_account = account()
    world["owners"][uid] = merchant_account
    world["created"][merchant_account] = int(at(enrolled).timestamp())
    return client, uid, merchant_account


async def test_the_current_year_is_preselected_and_the_enrolment_year_comes_first(client_factory, world):
    client, uid, merchant_account = await merchant(client_factory, world, "2027-01-03T00:00:00")
    answer = (await client.get("/connect/api/v1/fee-statements")).json()
    assert (answer["enabled"], answer["year"], answer["years"], answer["exportable"]) == (True, 2027, [2027], False)
    assert (await client.get("/connect/api/v1/fee-statements?year=2026")).status_code == 422
    export = await client.get("/connect/api/v1/fee-statements/export?year=2027")
    assert export.status_code == 409 and export.json()["detail"] == "TAX_YEAR_OPEN"
    assert (await client.get("/connect/api/v1/fee-statements/export?year=2028")).status_code == 409


async def test_the_merchant_enrolment_date_wins_over_the_stripe_account_age(client_factory, world, monkeypatch):
    client, uid, merchant_account = await merchant(client_factory, world, "2021-06-01T00:00:00")
    services = module()
    monkeypatch.setattr(services.MerchantService, "merchant_accounts", AsyncMock(return_value=[
        {"account_type": "company", "account_id": merchant_account, "merchant": True,
         "merchant_since": "2026-05-02T09:30:00"}]))
    answer = (await client.get("/connect/api/v1/fee-statements")).json()
    assert answer["years"] == [2027, 2026]


async def test_statements_documents_and_the_closed_year_export_reconcile(client_factory, world):
    client, uid, merchant_account = await merchant(client_factory, world)
    first = await record(merchant_account, uid, "2026-11-03T08:00:00", 1000, 190, label="Course \"A\", basic")
    await record(merchant_account, uid, "2026-11-20T08:00:00", 333, 63)
    await record(merchant_account, uid, "2026-11-21T08:00:00", 1, 0, currency="usd", status="unregistered")
    await record(merchant_account, uid, "2026-12-31T23:59:59", 250, 48)
    await service().run(now=at("2026-12-01T00:00:00"))
    correction = await record(merchant_account, uid, "2026-12-10T08:00:00", -400, -76, kind="correction", origin=first)
    await service().on_recorded({"id": correction.id, "kind": "correction"})
    await service().run(now=at("2027-01-01T00:00:00"))

    listed = (await client.get("/connect/api/v1/fee-statements?year=2026")).json()
    assert listed["exportable"] and listed["years"] == [2027, 2026, 2025, 2024]
    by_period = {(item["period"], item["currency"]): item for item in listed["statements"]}
    november = by_period[("2026-11", "eur")]
    assert (november["net"], november["tax"], november["gross"]) == (13.33, 2.53, 15.86)
    assert november["credit_notes"][0]["gross"] == 4.76 and november["credit_notes"][0]["number"]
    assert by_period[("2026-11", "usd")]["tax_mode"] == "exempt"

    document = await client.get(f"/connect/api/v1/fee-statements/{november['id']}/document")
    assert document.status_code == 200 and document.json()["url"].startswith("https://invoice.stripe.test/")
    redirect = await client.get(f"/connect/api/v1/fee-statements/{november['id']}/document?view=pdf")
    assert redirect.status_code == 307 and redirect.headers["location"].endswith("/pdf")

    response = await client.get("/connect/api/v1/fee-statements/export?year=2026")
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/csv")
    assert '"Course ""A"", basic"' in response.text and "\r\n" in response.text
    table = list(csv.DictReader(io.StringIO(response.text)))
    assert list(table[0]) == ["date", "kind", "payment_reference", "document_type", "document_number", "period",
                              "currency", "fee_basis", "fee_net", "fee_tax", "fee_gross", "tax_status", "tax_rate",
                              "tax_country", "origin_reference", "label"]
    totals = {}
    for row in table:
        key = (row["document_number"], row["currency"])
        found = totals.setdefault(key, [Decimal(0)] * 3)
        for index, column in enumerate(("fee_net", "fee_tax", "fee_gross")): found[index] += Decimal(row[column])
    for item in listed["statements"]:
        assert totals[(item["number"], item["currency"].upper())] == [Decimal(str(item[name])) for name in
                                                                       ("net", "tax", "gross")]
        for note in item["credit_notes"]:
            assert totals[(note["number"], note["currency"].upper())] == [-Decimal(str(note[name])) for name in
                                                                           ("net", "tax", "gross")]
    credit = next(row for row in table if row["document_type"] == "credit_note")
    assert credit["origin_reference"] == first.reference and credit["payment_reference"] == first.reference
    assert credit["fee_gross"] == "-4.76" and credit["date"].startswith("2026-12-10")
    assert ("2026-12", "eur") in by_period and len(table) == 5


async def test_foreign_statements_answer_404(client_factory, world):
    owner, uid, merchant_account = await merchant(client_factory, world)
    await record(merchant_account, uid, "2026-10-03T08:00:00", 100, 19)
    await service().run(now=at("2026-11-01T00:00:00"))
    statement = (await statements(merchant_account))[0]
    stranger, _, _ = await merchant(client_factory, world)
    for path in (f"/connect/api/v1/fee-statements/{statement.id}/document",
                 f"/connect/api/v1/fee-statements/{statement.id}/document?view=url"):
        response = await stranger.get(path)
        assert response.status_code == 404 and response.json()["detail"] == "UNKNOWN_STATEMENT"
    listed = (await stranger.get("/connect/api/v1/fee-statements?year=2026")).json()
    assert listed["statements"] == []
    assert (await owner.get(f"/connect/api/v1/fee-statements/{statement.id}/document")).status_code == 200


async def test_disabled_fees_hide_the_section(client_factory, world, monkeypatch):
    config = module("config")
    monkeypatch.setattr(module().FeeService, "collection", config.FeeCollection.DISABLED)
    client, _, _ = await merchant(client_factory, world)
    answer = (await client.get("/connect/api/v1/fee-statements")).json()
    assert answer["enabled"] is False and answer["statements"] == []


async def test_suppressed_and_failed_mail_keep_the_invoice_reachable(client_factory, world, monkeypatch):
    from webfluid.core.ext import events, mail
    from importlib import import_module
    compliance = import_module("additives.compliance.services")
    notices = compliance.NoticeService
    monkeypatch.setattr(compliance.CountryService, "fallback", "US")
    client, uid, merchant_account = await merchant(client_factory, world)
    category = module().StatementService.category()
    answer = await events.request("compliance_email:update", {"uid": uid, "choices": {category: False}})
    assert answer["ok"] and answer["categories"][category]["active"] is False
    await record(merchant_account, uid, "2026-10-03T08:00:00", 100, 19)
    await service().run(now=at("2026-11-01T00:00:00"))
    await delivered()
    statement = (await statements(merchant_account))[0]
    assert statement.status == "mailed" and world["sent"] == []
    reference = module().StatementService.mail_reference(statement)
    assert (await notices.get(reference))["error"] == "SUPPRESSED:deselected"
    await service().run(now=at("2026-11-02T00:00:00"))
    await notices.deliver()
    assert world["sent"] == []
    listed = (await client.get("/connect/api/v1/fee-statements?year=2026")).json()
    assert listed["statements"][0]["mail"] == "mail_suppressed" and listed["statements"][0]["issued"]
    assert (await client.get(f"/connect/api/v1/fee-statements/{statement.id}/document")).status_code == 200

    await events.request("compliance_email:update", {"uid": uid, "choices": {category: True}})
    other = account()
    world["owners"][uid] = other
    await record(other, uid, "2026-10-03T08:00:00", 100, 19)
    sent = world["sent"]

    async def broken(**kwargs):
        raise ConnectionError("smtp down")

    monkeypatch.setattr(mail, "asend", broken)
    for hour in range(2): await service().run(now=at(f"2026-11-01T0{hour}:00:00"))
    await delivered()
    found = (await statements(other))[0]
    reference = module().StatementService.mail_reference(found)
    assert found.status == "mailed" and (await notices.get(reference))["state"] == "failed"
    listed = (await client.get("/connect/api/v1/fee-statements?year=2026")).json()
    assert [item["mail"] for item in listed["statements"]] == ["mail_failed"]
    assert (await client.get(f"/connect/api/v1/fee-statements/{found.id}/document")).status_code == 200

    async def accept(**kwargs):
        sent.append(kwargs)

    monkeypatch.setattr(mail, "asend", accept)
    assert await notices.send(reference) is True
    await notices.deliver()
    assert len(sent) == 1 and found.number in sent[0]["subject"]


async def test_german_platform_without_registration_cites_paragraph_19(fluid, world, monkeypatch):
    from additives.compliance.services import TermsService
    monkeypatch.setattr(TermsService, "operator", {"name": "Plattform", "address": {"country": "DE"}})
    from statement_helpers_integration import user
    merchant_account, uid = account(), await user()
    await record(merchant_account, uid, "2026-10-03T08:00:00", 100, 0, status="unregistered")
    await service().run(now=at("2026-11-01T00:00:00"))
    statement = (await statements(merchant_account))[0]
    invoice = world["stripe"].invoices[statement.invoice_id]
    assert statement.tax_mode == "exempt" and statement.language == "de"
    assert "§ 19 UStG" in invoice["description"] and "Plattformgebühren für Oktober 2026" in invoice["description"]
    assert world["stripe"].lines[statement.invoice_id][0]["taxes"] == []
    await delivered()
    assert "Oktober 2026" in world["sent"][0]["body"]["plain"]
