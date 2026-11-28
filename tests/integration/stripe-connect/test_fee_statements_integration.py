import asyncio, pytest, pytest_asyncio
from statement_helpers_integration import (
    account, at, credit_notes, delivered, fake_stripe, mailbox, module, record, rows, service, statements,
    user,
)


@pytest.fixture
def stripe_fake(monkeypatch):
    fake = fake_stripe(monkeypatch)
    fake.clock = int(at("2026-11-01T00:00:30").timestamp())
    return fake


@pytest_asyncio.fixture
async def sent(monkeypatch):
    await delivered()
    yield mailbox(monkeypatch)
    await delivered()


async def test_december_is_billed_on_the_first_of_january_and_january_waits(fluid, stripe_fake, sent):
    merchant, uid = account(), await user()
    await record(merchant, uid, "2026-12-05T10:00:00", 100, 19)
    await record(merchant, uid, "2026-12-31T23:59:59", 250, 48)
    january = await record(merchant, uid, "2027-01-01T00:00:00", 300, 57)
    await service().run(now=at("2027-01-01T00:00:00"))
    found = await statements(merchant)
    assert [(item.year, item.month, item.lines, item.net, item.tax, item.gross, item.status) for item in found] == [
        (2026, 12, 2, 350, 67, 417, "mailed")]
    await delivered()
    invoice = stripe_fake.invoices[found[0].invoice_id]
    assert invoice["status"] == "paid" and invoice["total"] == 417 and invoice["automatic_tax"] == {"enabled": False}
    lines = stripe_fake.lines[invoice["id"]]
    assert [(line["amount"], [tax["amount"] for tax in line["taxes"]]) for line in lines] == [(100, [19]), (250, [48])]
    assert all(line["metadata"]["payment_reference"].startswith("pay_") for line in lines)
    assert len(sent) == 1 and found[0].number in sent[0]["body"]["plain"]
    assert "Dezember 2026" in sent[0]["body"]["plain"] and sent[0]["body"]["html"].lower().startswith("<!doctype")
    assert found[0].number in sent[0]["subject"] and " – " in sent[0]["subject"]
    link = f"https://invoice.stripe.test/{found[0].invoice_id}"
    assert link in sent[0]["body"]["plain"] and link in sent[0]["body"]["html"]
    assert sent[0]["body"]["plain"].index(link) < sent[0]["body"]["plain"].index("tab=payments&view=fees")
    assert f"https://pay.stripe.test/{found[0].invoice_id}/pdf" in sent[0]["body"]["plain"]
    assert "bereits bei Ihren Zahlungen einbehalten" in sent[0]["body"]["plain"]
    assert {row.id: row.statement_id for row in await rows(merchant)}[january.id] is None

    await service().run(now=at("2027-01-01T06:00:00"))
    await delivered()
    assert len(await statements(merchant)) == 1 and len(sent) == 1 and len(stripe_fake.invoices) == 1
    await service().run(now=at("2027-02-01T00:00:00"))
    found = await statements(merchant)
    assert [(item.year, item.month, item.net) for item in found] == [(2026, 12, 350), (2027, 1, 300)]


async def test_empty_months_and_pending_rows_create_no_invoice(fluid, stripe_fake, sent):
    merchant, uid = account(), await user()
    await record(merchant, uid, "2026-09-10T08:00:00", 100, 19)
    await record(merchant, uid, "2026-10-12T08:00:00", 100, 19, status="pending")
    await record(merchant, uid, "2026-10-13T08:00:00", 100, 19, state="expected")
    await service().run(now=at("2026-11-01T00:00:00"))
    assert [(item.year, item.month) for item in await statements(merchant)] == [(2026, 9)]
    other = account()
    await service().run(now=at("2026-11-01T00:00:00"))
    assert await statements(other) == []


async def test_several_payments_mixed_tax_states_and_currencies(fluid, stripe_fake, sent):
    merchant, uid = account(), await user()
    await record(merchant, uid, "2026-10-01T08:00:00", 100, 19)
    await record(merchant, uid, "2026-10-02T08:00:00", 200, 0, status="untaxed", reason="reverse_charge")
    await record(merchant, uid, "2026-10-03T08:00:00", 300, 0, status="unregistered")
    await record(merchant, uid, "2026-10-04T08:00:00", 1000, 0, currency="usd", status="unregistered")
    await service().run(now=at("2026-11-01T00:00:00"))
    found = {item.currency: item for item in await statements(merchant)}
    assert set(found) == {"eur", "usd"}
    eur, usd = found["eur"], found["usd"]
    assert (eur.tax_mode, eur.lines, eur.gross) == ("recorded", 3, 619)
    assert (usd.tax_mode, usd.lines, usd.gross) == ("exempt", 1, 1000)
    lines = stripe_fake.lines[eur.invoice_id]
    reasons = [[tax.get("taxability_reason") for tax in line["taxes"]] for line in lines]
    assert reasons == [["standard_rated"], ["reverse_charge"], ["not_collecting"]]
    assert stripe_fake.invoices[eur.invoice_id]["total"] == 619
    assert stripe_fake.lines[usd.invoice_id][0]["taxes"] == []
    assert stripe_fake.invoices[usd.invoice_id]["description"]


async def test_a_refund_before_the_close_is_a_negative_line_on_the_same_invoice(fluid, stripe_fake, sent):
    merchant, uid = account(), await user()
    fee = await record(merchant, uid, "2026-10-03T08:00:00", 100, 19)
    await record(merchant, uid, "2026-10-20T08:00:00", -100, -19, kind="correction", origin=fee)
    other = await record(merchant, uid, "2026-10-21T08:00:00", 50, 10)
    await record(merchant, uid, "2026-10-22T08:00:00", -20, -4, kind="correction", origin=other)
    await service().run(now=at("2026-11-01T00:00:00"))
    found = await statements(merchant)
    assert [(item.lines, item.net, item.tax, item.gross) for item in found] == [(4, 30, 6, 36)]
    lines = stripe_fake.lines[found[0].invoice_id]
    assert [line["amount"] for line in lines] == [100, -100, 50, -20]
    assert lines[1]["metadata"]["origin"] == fee.key and stripe_fake.invoices[found[0].invoice_id]["status"] == "paid"


async def test_a_full_refund_in_the_month_gives_a_paid_zero_invoice(fluid, stripe_fake, sent):
    merchant, uid = account(), await user()
    fee = await record(merchant, uid, "2026-10-03T08:00:00", 100, 19)
    await record(merchant, uid, "2026-10-04T08:00:00", -100, -19, kind="correction", origin=fee)
    await service().run(now=at("2026-11-01T00:00:00"))
    found = (await statements(merchant))[0]
    assert found.gross == 0 and stripe_fake.invoices[found.invoice_id]["status"] == "paid"
    assert ("pay", f"{found.reference}:pay") not in stripe_fake.calls


async def test_a_refund_after_the_close_becomes_a_linked_credit_note(fluid, stripe_fake, sent):
    from webfluid.core.ext import events
    merchant, uid = account(), await user()
    fee = await record(merchant, uid, "2026-10-03T08:00:00", 100, 19)
    await service().run(now=at("2026-11-01T00:00:00"))
    statement = (await statements(merchant))[0]
    correction = await record(merchant, uid, "2026-11-10T08:00:00", -40, -8, kind="correction", origin=fee)
    await service().on_recorded({"id": correction.id, "kind": "correction", "account_id": merchant})
    await service().on_recorded({"id": correction.id, "kind": "correction", "account_id": merchant})
    await service().run(now=at("2026-11-20T00:00:00"))
    await delivered()
    notes = await credit_notes(merchant)
    from webfluid.core.ext import db
    from webfluid.extensions.security.models import User
    from sqlalchemy import select
    async with db.async_executor(model=User) as e:
        address = (await e.exec(select(User.email).where(User.id == uid))).first()
    owner = [item for item in sent if item["to"] == address]
    mails = [item for item in owner if notes[0].credit_note_id in item["body"]["plain"]]
    assert len(owner) == 2 and len(mails) == 1 and notes[0].mailed_at is not None
    plain = mails[0]["body"]["plain"]
    assert notes[0].number in mails[0]["subject"] and statement.number in plain
    credit_link = plain.index(f"https://pay.stripe.test/{notes[0].credit_note_id}/pdf")
    assert credit_link < plain.index(f"https://invoice.stripe.test/{statement.invoice_id}")
    assert [(note.statement_id, note.status, note.net, note.tax, note.gross) for note in notes] == [
        (statement.id, "issued", 40, 8, 48)]
    note = stripe_fake.notes[notes[0].credit_note_id]
    assert note["invoice"] == statement.invoice_id and note["out_of_band_amount"] == 48
    assert note["lines"][0]["invoice_line_item"] == stripe_fake.lines[statement.invoice_id][0]["id"]
    assert {row.id: row.statement_id for row in await rows(merchant)}[correction.id] == statement.id
    await service().run(now=at("2026-12-01T00:00:00"))
    assert len(await statements(merchant)) == 1 and len(stripe_fake.notes) == 1
    assert events.has_event("stripe-connect_fee:recorded")


async def test_a_late_payment_event_lands_once_on_the_next_statement(fluid, stripe_fake, sent):
    merchant, uid = account(), await user()
    await record(merchant, uid, "2026-10-03T08:00:00", 100, 19)
    await service().run(now=at("2026-11-01T00:00:00"))
    late = await record(merchant, uid, "2026-10-30T08:00:00", 70, 13)
    await service().run(now=at("2026-11-15T00:00:00"))
    assert len(await statements(merchant)) == 1
    await service().run(now=at("2026-12-01T00:00:00"))
    found = await statements(merchant)
    assert [(item.year, item.month, item.net) for item in found] == [(2026, 10, 100), (2026, 11, 70)]
    line = stripe_fake.lines[found[1].invoice_id][0]
    assert line["period"]["start"] == int(at("2026-10-30T08:00:00").timestamp())
    assert {row.id: row.statement_id for row in await rows(merchant)}[late.id] == found[1].id


async def test_catch_up_bills_every_closed_month(fluid, stripe_fake, sent):
    merchant, uid = account(), await user()
    await record(merchant, uid, "2026-08-03T08:00:00", 10, 2)
    await record(merchant, uid, "2026-10-03T08:00:00", 30, 6)
    await service().run(now=at("2026-11-20T00:00:00"))
    assert [(item.month, item.net) for item in await statements(merchant)] == [(8, 10), (10, 30)]


@pytest.mark.parametrize("step", ["create", "add_lines", "finalize", "pay"])
async def test_a_restart_after_stripe_already_acted_never_issues_twice(fluid, stripe_fake, sent, step):
    merchant, uid = account(), await user()
    await record(merchant, uid, "2026-10-03T08:00:00", 100, 19)
    await record(merchant, uid, "2026-10-04T08:00:00", 200, 38)
    stripe_fake.crash = step
    await service().run(now=at("2026-11-01T00:00:00"))
    first = (await statements(merchant))[0]
    assert first.status in ("claimed", "created", "finalized") and first.error
    await service().run(now=at("2026-11-01T00:01:00"))
    await delivered()
    found = await statements(merchant)
    assert len(found) == 1 and found[0].status == "mailed" and len(sent) == 1
    assert len(stripe_fake.invoices) == 1 and len(stripe_fake.lines[found[0].invoice_id]) == 2


async def test_a_crash_before_the_local_write_is_resumed_from_the_stripe_reference(fluid, stripe_fake, sent):
    merchant, uid = account(), await user()
    await record(merchant, uid, "2026-10-03T08:00:00", 100, 19)
    await service().claim(at("2026-11-01T00:00:00"))
    statement = (await statements(merchant))[0]
    built = await service().request(statement, await rows(merchant))
    await module("services.statements.common").ask("stripe_invoice:issue", {**built["payload"], "until": "paid"})
    assert len(stripe_fake.invoices) == 1
    await service().run(now=at("2026-11-01T00:30:00"))
    found = (await statements(merchant))[0]
    assert found.status == "mailed" and len(stripe_fake.invoices) == 1
    assert [step for step, _ in stripe_fake.calls].count("create") == 1


async def test_parallel_workers_claim_and_issue_once(fluid, stripe_fake, sent):
    merchant, uid = account(), await user()
    for day in range(1, 6): await record(merchant, uid, f"2026-10-0{day}T08:00:00", 100, 19)
    now = at("2026-11-01T00:00:00")
    claimed = await asyncio.gather(service().claim(now, merchant), service().claim(now, merchant))
    assert sorted(len(item) for item in claimed) == [0, 1]
    statement_id = (await statements(merchant))[0].id
    results = await asyncio.gather(service().issue(statement_id, now), service().issue(statement_id, now))
    assert sorted(str(item) for item in results) == ["None", "paid"]
    assert len(stripe_fake.invoices) == 1 and len(stripe_fake.lines[next(iter(stripe_fake.invoices))]) == 5


async def test_large_months_continue_on_numbered_parts(fluid, stripe_fake, sent, monkeypatch):
    monkeypatch.setattr(module("services.statements.claims"), "LINE_LIMIT", 3)
    merchant, uid = account(), await user()
    fee = await record(merchant, uid, "2026-10-01T08:00:00", 100, 19)
    await record(merchant, uid, "2026-10-01T09:00:00", -50, -9, kind="correction", origin=fee)
    for day in range(2, 6): await record(merchant, uid, f"2026-10-0{day}T08:00:00", 10, 2)
    await service().run(now=at("2026-11-01T00:00:00"))
    found = await statements(merchant)
    assert [(item.part, item.lines) for item in found] == [(1, 3), (2, 3)]
    assert len({item.invoice_id for item in found}) == 2
