from fastapi import HTTPException
from sqlalchemy import select
from uuid import uuid4
import pytest
from purchase_world_integration import (
    PASSWORD, agreement, buy, bundle_of, fluid_archive, fluid_withdrawals, mails, offer, settle,
    shop as seed, until, world,
)
from purchase_world import purchase_of, requesting


async def test_direct_b2c_purchase_confirms_before_payment_and_concludes_after(fluid, world, mails):
    async with requesting(fluid):
        s = await seed()
        found = await offer(s)
        assert found["available"] and found["audiences"] == ["B2C"] and found["mor"] == "partner"
        view = found["offers"]["B2C"]
        assert view["kind"] == "B2C" and view["price"]["purchasable"]
        assert view["price"]["total"] == {"net": 10000, "tax": 1900, "gross": 11900}
        markdown = view["document"]["markdown"]
        assert "Shop \\\"Digital\\\" GmbH" in markdown or 'Shop "Digital" GmbH' in markdown
        assert "Lizenzmodell und Updates" in markdown and "Plattform und Vertragspartner" in markdown
        assert "Widerrufsbelehrung" in markdown
        assert {item["id"] for item in view["statements"]} >= {"terms"}
        assert [item["name"] for item in view["attachments"]] == [f"EULA {s.package}"]

        with pytest.raises(HTTPException) as missing:
            await buy(s, view, accepted=["terms"])
        assert missing.value.status_code == 422
        assert world.created == []

        created = await buy(s, view)
        payment = world.created[-1]
        assert payment["line_items"] == [{"amount": 100.0, "name": s.package, "quantity": 1, "currency": "eur",
                                          "tax_behavior": "exclusive", "tax_code": "txcd_10202000"}]
        assert payment["account_id"] == "acct_seller" and payment["b2c_only"] is True
        stored = await purchase_of(created["id"])
        assert stored.agreement == created["agreement"] and stored.withdrawal_waived
        summary = stored.references["compliance"]
        assert summary["digest"] == view["digest"] and summary["mor"] == "partner"
        assert summary["total"]["gross"] == 11900
        confirmed = await agreement(created["agreement"])
        assert confirmed["status"] == "confirmed" and confirmed["number"] is None
        assert {item["id"] for item in confirmed["statements"] if item.get("accepted")} == \
            {item["id"] for item in view["statements"]}

        concluded = await settle(world, created)
        assert concluded["status"] == "concluded" and concluded["number"].startswith("OCEAN-")
        assert concluded["reference"] == f"purchase:{created['id']}"
        assert concluded["confirmation"]["required"] and concluded["confirmation"]["sent"]
        assert concluded["confirmed_at"] <= concluded["concluded_at"]
        received = [entry for entry in mails if entry["to"] == s.buyer.email]
        assert len([entry for entry in received if "payment receipt" in entry["subject"]]) == 1
        mail = next(entry for entry in received if entry.get("attachments"))
        names = [item["filename"] for item in mail.get("attachments") or []]
        assert f"{concluded['number']}.pdf" in names
        stored = await purchase_of(created["id"])
        assert stored.status == "paid" and stored.key_id is not None
        assert stored.references["compliance"]["number"] == concluded["number"]

        from additives.ocean.services import OfferService
        assert await OfferService.unlocked(stored)
        await OfferService.performed(stored)
        performed = await agreement(created["agreement"])
        assert performed["performance_at"] and performed["confirmation"]["before_performance"] is True
        archive = await fluid_archive(created["agreement"])
        assert archive["holder"] == {"kind": "account", "uid": s.seller}


async def test_platform_mor_b2b_keeps_the_platform_as_holder(fluid, world, mails):
    async with requesting(fluid):
        world.partner = "platform"
        s = await seed()
        found = await offer(s, "B2B")
        assert found["mor"] == "platform" and found["partner"] == "platform"
        view = found["offers"]["B2B"]
        assert "business" in {item["id"] for item in view["statements"]}
        assert view["withdrawal"]["right"] == "none"
        created = await buy(s, view, "B2B")
        assert world.created[-1]["b2b_only"] is True
        assert world.created[-1]["line_items"][0]["tax_code"] == "txcd_10202003"
        concluded = await settle(world, created)
        assert concluded["status"] == "concluded" and concluded["kind"] == "B2B"
        assert not concluded["confirmation"]["required"]
        assert (await fluid_archive(created["agreement"]))["holder"]["kind"] == "platform"


async def test_gross_basis_follows_the_sellers_tax_behaviour(fluid, world, mails):
    async with requesting(fluid):
        world.behavior = "inclusive"
        s = await seed(price=119.0)
        view = (await offer(s))["offers"]["B2C"]
        assert view["price"]["basis"] == "gross" and view["price"]["total"]["gross"] == 11900
        await buy(s, view)
        assert world.created[-1]["line_items"][0]["tax_behavior"] == "inclusive"
        assert world.created[-1]["line_items"][0]["amount"] == 119.0


async def test_a_bundle_is_one_offer_with_every_eula_attached(fluid, world, mails):
    async with requesting(fluid):
        s = await seed()
        bundle, packages = await bundle_of(s, 3)
        found = await offer(s, "B2C", "bundle", bundle)
        view = found["offers"]["B2C"]
        assert sorted(item["name"] for item in view["attachments"]) == sorted(f"EULA {item}" for item in packages)
        for item in packages: assert item in view["document"]["markdown"]
        created = await buy(s, view, "B2C", "bundle", bundle)
        assert len(world.created[-1]["line_items"]) == 1 and world.created[-1]["line_items"][0]["amount"] == 150.0
        concluded = await settle(world, created)
        stored = await purchase_of(created["id"])
        assert [entry["target_id"] for entry in stored.references["eulas"]] == packages
        from webfluid.core.ext import db
        from additives.ocean.models.license import LicenseKey
        async with db.async_executor(model=LicenseKey) as e:
            keys = (await e.exec(select(LicenseKey).where(LicenseKey.uid == s.buyer.id))).all()
        assert {key.target_id for key in keys} >= set(packages) and concluded["status"] == "concluded"


async def test_a_seller_template_never_reaches_another_seller(fluid, world, mails):
    async with requesting(fluid):
        import httpx2
        from webfluid.core.ext import db
        from additives.ocean.models.maintainer import Publisher
        first, other = await seed(), await seed()
        client = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=fluid), base_url="https://ocean.test")
        name = f"tpl{uuid4().hex[:8]}"
        response = await client.post("/auth/api/v1/users/create", json={
            "username": name, "email": f"{name}@example.com", "password": PASSWORD},
            headers={"X-CSRF-Token": client.cookies.get("csrf_token") or ""})
        assert response.status_code == 200, response.text
        uid = (await client.get("/auth/api/v1/users/me")).json()["id"]
        async with db.async_executor(model=Publisher) as e:
            publisher = (await e.exec(select(Publisher).where(Publisher.id == first.publisher))).first()
            publisher.uid = uid
        source = (await client.get("/compliance/api/v1/templates/ocean/DE/B2C", params={
            "scope_kind": "seller", "scope_id": f"publisher-{first.publisher}"})).json()["default"]
        custom = source.replace("::: clause liability | Haftung\n",
                                "::: clause seller_note | Hinweis des Händlers\nNur bei Händler Eins.\n:::\n\n"
                                "::: clause liability | Haftung\n")
        saved = await client.put("/compliance/api/v1/templates/ocean/DE/B2C",
                                 headers={"X-CSRF-Token": client.cookies.get("csrf_token") or ""},
                                 json={"text": custom, "scope_kind": "seller",
                                       "scope_id": f"publisher-{first.publisher}", "language": "de"})
        assert saved.status_code == 200, saved.text
        foreign = await client.put("/compliance/api/v1/templates/ocean/DE/B2C",
                                   headers={"X-CSRF-Token": client.cookies.get("csrf_token") or ""},
                                   json={"text": custom, "scope_kind": "seller",
                                         "scope_id": f"publisher-{other.publisher}", "language": "de"})
        assert foreign.status_code == 403
        mine = (await offer(first))["offers"]["B2C"]
        theirs = (await offer(other))["offers"]["B2C"]
        assert "Nur bei Händler Eins." in mine["document"]["markdown"] and mine["terms"]["source"] == "custom"
        assert "Nur bei Händler Eins." not in theirs["document"]["markdown"] and theirs["terms"]["source"] == "default"
        await client.aclose()


async def test_an_unpurchasable_offer_is_refused_on_the_server(fluid, world, mails):
    async with requesting(fluid):
        s = await seed(price=42.0)
        view = (await offer(s))["offers"]["B2C"]
        world.enrolled = False
        refused = await offer(s)
        assert not refused["available"] and refused["reasons"]["B2C"]
        with pytest.raises(HTTPException) as error:
            await buy(s, view)
        assert error.value.status_code == 409 and error.value.detail["code"] == "CONTRACT_UNAVAILABLE"
        assert error.value.detail["reasons"]
        assert world.created == []


async def test_a_changed_offer_needs_a_new_confirmation(fluid, world, mails):
    async with requesting(fluid):
        s = await seed()
        view = (await offer(s))["offers"]["B2C"]
        from webfluid.core.ext import db
        from additives.ocean.models.additive import Additive
        async with db.async_executor(model=Additive) as e:
            package = (await e.exec(select(Additive).where(Additive.id == s.package))).first()
            package.price = 120.0
        with pytest.raises(HTTPException) as changed:
            await buy(s, view)
        assert changed.value.detail == "CONTRACT_CHANGED" and world.created == []


async def test_a_billing_country_mismatch_goes_through_the_review(fluid, world, mails):
    async with requesting(fluid):
        s = await seed()
        view = (await offer(s))["offers"]["B2C"]
        created = await buy(s, view)
        world.paid_in = "NL"
        from additives.ocean.events.payments import mark_paid
        await mark_paid(created["payment_id"])
        stored = await purchase_of(created["id"])
        assert stored.status == "review" and stored.key_id is None
        review = stored.references["review"]
        assert review["country"] == "nl" and review["reasons"] == ["unavailable"] and not review["available"]
        assert (await agreement(created["agreement"]))["status"] == "confirmed"
        from additives.ocean.services import SettlementService
        notice = await SettlementService.notify(created["id"])
        assert notice["kind"] == "review" and notice["reference"] == f"ocean:review:{created['id']}"


async def test_withdrawal_and_refund_run_through_compliance(fluid, world, mails):
    async with requesting(fluid):
        from additives.ocean.models.withdrawals import Withdrawal
        from additives.ocean.services import WithdrawalService
        from webfluid.core.ext import db
        s = await seed()
        view = (await offer(s))["offers"]["B2C"]
        created = await buy(s, view)
        await settle(world, created)
        declared = await WithdrawalService.declare(s.buyer.id, "additive", s.package, "platform", "Erika Muster",
                                                   "erika@example.invalid", "de")
        assert declared["status"] == "open" and declared["reference"]
        receipts = [entry for entry in mails if entry["to"] == "erika@example.invalid"]
        assert receipts, "the § 356a receipt goes out through compliance"
        withdrawal_id = WithdrawalService.parse(declared["id"])
        async with db.async_executor(model=Withdrawal) as e:
            row = (await e.exec(select(Withdrawal).where(Withdrawal.id == withdrawal_id))).first()
            assert row.refund_due_at is not None and row.recipient_id == s.seller
        state = await agreement(created["agreement"], True)
        assert state["withdrawal"]["right"] == "statutory"

        decided = await WithdrawalService.decide(s.seller, withdrawal_id, "accept")
        assert decided["status"] in ("accepted", "refunded")
        from additives.compliance.services import RefundService
        await RefundService.drain()

        async def refunded():
            purchase = await purchase_of(created["id"])
            return purchase.status == "refunded" and purchase

        purchase = await until(refunded)
        assert purchase and purchase.status == "refunded"
        async with db.async_executor(model=Withdrawal) as e:
            row = (await e.exec(select(Withdrawal).where(Withdrawal.id == withdrawal_id))).first()
            assert (row.status, row.refund_status) == ("refunded", "refunded")
        assert len(world.refunds) == 1 and world.refunds[0]["amount"] == 11900
        reference = world.refunds[0]["metadata"]["compliance_reference"]
        assert reference.startswith(f"ocean:withdrawal:{declared['reference']}")

        async def decided():
            listed = await fluid_withdrawals(created["agreement"])
            return listed and listed[-1]["status"] == "refunded"

        assert await until(decided)


async def test_the_audit_participant_continues_settlements(fluid, world, mails):
    async with requesting(fluid):
        from webfluid.core.ext import db, events
        from additives.ocean.models.purchase import Purchase
        from datetime import datetime, timedelta, UTC
        s = await seed()
        view = (await offer(s))["offers"]["B2C"]
        created = await buy(s, view)
        async with db.async_executor(model=Purchase) as e:
            row = (await e.exec(select(Purchase).where(Purchase.id == created["id"]))).first()
            row.created_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1)
        from additives.stripe.models.stripe import Payment
        async with db.async_executor(model=Payment) as e:
            payment = (await e.exec(select(Payment).where(Payment.id == created["payment_id"]))).first()
            payment.status = "paid"
        result = await events.request("ocean_compliance:audit", {"version": 1, "day": "2026-11-23"})
        items = {item["reference"]: item for item in result["items"]}
        assert items[f"purchase:{created['id']}"]["status"] == "continued"
        stored = await purchase_of(created["id"])
        assert stored.status == "paid"
        result = await events.request("ocean_compliance:audit", {"version": 1, "day": "2026-11-23"})
        statuses = {item["status"] for item in result["items"]}
        assert statuses <= {"continued", "waiting_provider", "waiting_client", "decision_required", "failed", "ok"}
        assert (await purchase_of(created["id"])).references["compliance"]["number"]


async def test_an_unsupported_billing_country_has_no_offer_and_no_buy_button(fluid, world, mails):
    from additives.ocean.services import ContractService
    async with requesting(fluid):
        s = await seed()
        world.billing = "FR"
        refused = await offer(s)
        assert not refused["available"] and refused["audiences"] == []
        assert "COUNTRY_UNSUPPORTED" in refused["reasons"]["B2C"] and refused["country"] == "FR"
        assert refused["outcomes"]["B2C"]["status"] == "unsupported" and refused["outcomes"]["B2C"]["action"] == "block"
        await ContractService.refresh(True)
        assert ContractService.available(None, "fr") is False and ContractService.available(None, "de") is True
        assert ContractService.available(None, None) is None
        world.billing = None
        with pytest.raises(HTTPException) as missing:
            await offer(s)
        assert missing.value.detail == "BILLING_COUNTRY_REQUIRED"
        with pytest.raises(HTTPException) as setup:
            await buy(s, {"offer": "o" * 24, "digest": "d" * 64, "statements": []})
        assert setup.value.detail == "PAYMENT_SETUP_REQUIRED"
        with pytest.raises(HTTPException) as unconfirmed:
            await buy(s, {"offer": None, "digest": None, "statements": []})
        assert unconfirmed.value.detail == "CONTRACT_CONFIRMATION_REQUIRED" and world.created == []


async def test_unknown_payment_documents_hold_the_settlement(fluid, world, mails):
    from webfluid.core.ext import events
    from additives.ocean.events.payments import mark_paid
    async with requesting(fluid):
        s = await seed()
        view = (await offer(s))["offers"]["B2C"]
        created = await buy(s, view)
        registry = events._queries._queries["stripe_payment:documents"]
        working = registry["handlers"]

        async def broken(data):
            raise RuntimeError("Stripe is unreachable")

        registry["handlers"] = [events._queries._ctx_decorator(broken)]
        try:
            world.paid_in = "NL"
            await mark_paid(created["payment_id"])
            held = await purchase_of(created["id"])
            assert held.status == "open" and held.key_id is None
        finally:
            registry["handlers"] = working
        world.paid_in = "DE"
        await mark_paid(created["payment_id"])
        assert (await purchase_of(created["id"])).status == "paid"


async def test_an_unavailable_review_is_refunded_and_never_licensed(fluid, world, mails):
    from webfluid.core.ext import db
    from additives.compliance.services import RefundService
    from additives.ocean.events.payments import mark_paid
    from additives.ocean.models.purchase import Purchase
    from additives.ocean.services import SettlementService
    from additives.stripe.models.stripe import Payment
    async with requesting(fluid):
        s = await seed()
        view = (await offer(s))["offers"]["B2C"]
        created = await buy(s, view)
        world.paid_in = "NL"
        world.charge = {"id": "ch_review", "amount": 11900, "amount_refunded": 0}
        async with db.async_executor(model=Payment) as e:
            payment = (await e.exec(select(Payment).where(Payment.id == created["payment_id"]))).first()
            payment.status = "paid"
        await mark_paid(created["payment_id"])
        async with db.async_executor(model=Purchase) as e:
            row = (await e.exec(select(Purchase).where(Purchase.id == created["id"]))).first()
            assert row.status == "review" and not row.references["review"]["available"]
            pending = await SettlementService.pending_for(e, s.buyer.id)
            selling = await SettlementService.pending_for(e, s.seller)
        assert pending == (created["id"], True) and selling == (created["id"], False)
        await SettlementService.sweep()
        await RefundService.drain()

        async def closed():
            purchase = await purchase_of(created["id"])
            return purchase.status == "refunded" and purchase.references["review"].get("outcome") and purchase

        purchase = await until(closed)
        assert purchase and purchase.key_id is None
        assert purchase.references["review"]["outcome"] == "unavailable"
        assert (await agreement(created["agreement"]))["status"] == "cancelled"
        assert len(world.refunds) == 1


async def test_a_reconfirmed_review_concludes_a_new_agreement(fluid, world, mails):
    import json
    from webfluid.core.ext import db
    from additives.ocean.models.purchase import Purchase
    from additives.ocean.services import OfferService, SettlementService
    async with requesting(fluid):
        s = await seed()
        view = (await offer(s))["offers"]["B2C"]
        created = await buy(s, view)
        async with db.async_executor(model=Purchase) as e:
            row = (await e.exec(select(Purchase).where(Purchase.id == created["id"]))).first()
            row.status = "review"
            row.documents = json.dumps({**row.references, "review": {
                "country": "de", "previous_country": "de", "reasons": ["price"], "available": True,
                "detected_at": "2026-11-23T00:00:00Z"}})
        state = await SettlementService.reconfirmation(s.buyer, created["id"])
        assert state["available"] and state["pending"] and state["contract"]["kind"] == "B2C"
        fresh = state["contract"]
        with pytest.raises(HTTPException) as unconfirmed:
            await SettlementService.reconfirm(s.buyer, created["id"], None, None, [])
        assert unconfirmed.value.detail == "CONTRACT_CONFIRMATION_REQUIRED"
        done = await SettlementService.reconfirm(s.buyer, created["id"], fresh["offer"], fresh["digest"],
                                                 [item["id"] for item in fresh["statements"]])
        assert done["status"] == "paid" and done["agreement"] != created["agreement"]
        assert (await agreement(created["agreement"]))["status"] == "cancelled"
        purchase = await purchase_of(created["id"])
        assert purchase.agreement == done["agreement"] and purchase.key_id is not None
        assert purchase.references["reconfirmed"]["previous"]["agreement"] == created["agreement"]
        concluded = await OfferService.conclude(created["id"])
        assert concluded["status"] == "concluded" and concluded["agreement"] == done["agreement"]


async def test_template_rights_follow_the_merchant_and_the_platform_mode(fluid, world, monkeypatch):
    from webfluid.core.ext import events
    from additives.ocean.services import PlatformService
    async with requesting(fluid):
        s = await seed()
        admin = await PlatformService.admin_uid()

        async def allowed(uid, action, scope):
            answer = await events.request("ocean_compliance:authorize", {"version": 1, "uid": uid,
                                                                         "action": action, "scope": scope})
            return answer["allowed"]

        own = {"kind": "seller", "id": f"publisher-{s.publisher}"}
        default, central = {"kind": "default", "id": ""}, {"kind": "platform", "id": ""}
        assert await allowed(s.seller, "templates.write", own)
        assert await allowed(s.seller, "templates.read", own)
        assert not await allowed(s.buyer.id, "templates.read", own)
        assert not await allowed(s.seller, "templates.write", default)
        assert await allowed(s.seller, "templates.read", default)
        assert not await allowed(s.seller, "templates.write", central)
        assert not await allowed(admin, "templates.write", central)
        assert await allowed(admin, "templates.read", central)
        monkeypatch.setattr(PlatformService, "partner", PlatformService.PLATFORM)
        assert await allowed(admin, "templates.write", central)
        assert not await allowed(s.seller, "templates.write", own)
        monkeypatch.setattr(PlatformService, "partner", PlatformService.SELLER)
        entry = events._queries._queries["stripe-connect_merchant-account"]
        working = entry["handlers"]

        async def pending(data):
            return {"enrolled": True, "onboarded": False, "account_id": "acct_seller"}

        entry["handlers"] = [events._queries._ctx_decorator(pending)]
        try:
            assert not await allowed(s.seller, "templates.write", own)
            assert await allowed(s.seller, "templates.read", own)
        finally:
            entry["handlers"] = working


async def test_the_platform_refunds_a_confirmed_escalation_through_compliance(fluid, world, mails, monkeypatch):
    from additives.compliance.services import RefundService
    from additives.ocean.services import EscalationService, PlatformService, WithdrawalService
    async with requesting(fluid):
        s = await seed()
        view = (await offer(s))["offers"]["B2C"]
        created = await buy(s, view)
        await settle(world, created)
        admin = await PlatformService.admin_uid()
        declared = await WithdrawalService.declare(s.buyer.id, "additive", s.package, "platform", "Erika Muster",
                                                   "erika@example.invalid", "de")
        number = WithdrawalService.parse(declared["id"])
        assert (await WithdrawalService.decide(s.seller, number, "deny"))["status"] == "declined"
        escalation = EscalationService.parse(await EscalationService.escalate(s.buyer.id, number, admin))
        await EscalationService.decide(admin, escalation, "confirm", "Frist abgelaufen")
        with pytest.raises(HTTPException) as forbidden:
            await EscalationService.decide(admin, escalation, "refund")
        assert forbidden.value.detail == "PLATFORM_REFUND_NOT_AUTHORIZED" and world.refunds == []
        monkeypatch.setattr(EscalationService, "platform_refunds", True)
        await EscalationService.decide(admin, escalation, "refund")
        await RefundService.drain()

        async def refunded():
            return (await purchase_of(created["id"])).status == "refunded"

        assert await until(refunded) and len(world.refunds) == 1
        assert world.refunds[0]["metadata"]["compliance_reason"] == "withdrawal"

        async def decided():
            listed = await fluid_withdrawals(created["agreement"])
            return listed and listed[-1]["status"] == "refunded"

        assert await until(decided)


async def test_downloads_carry_the_eula_the_buyer_agreed_to(fluid, world, mails, monkeypatch):
    import io, tarfile
    from types import SimpleNamespace
    from webfluid.core.ext import db
    from additives.ocean.api.v1 import download
    from additives.ocean.models.additive import Additive, AdditiveRelease
    from additives.ocean.services import ComplianceService, LicenseService, ReleaseService
    monkeypatch.setattr(ReleaseService, "read_release", lambda *_: ReleaseService._pack([("demo.py", b"pass")]))
    async with requesting(fluid):
        s = await seed()
        LicenseService.write_document("EULA", "additives", s.package, "# Agreed EULA\n\nLicensee {{ licensee }}\n")
        view = (await offer(s))["offers"]["B2C"]
        created = await buy(s, view)
        await settle(world, created)
        entry = (await purchase_of(created["id"])).references["eulas"][0]
        assert entry["template"] and entry["custom"] is True
        LicenseService.write_document("EULA", "additives", s.package, "# Changed EULA\n\nLicensee {{ licensee }}\n")
        async with db.async_executor(model=Additive) as e:
            agreed = await ComplianceService.purchased_license(e, s.buyer.id, "additive", s.package)
            package = (await e.exec(select(Additive).where(Additive.id == s.package))).first()
            release = (await e.exec(select(AdditiveRelease).where(AdditiveRelease.aid == s.package))).first()
            archive, names, _ = await download._assemble("additives", package, release,
                                                         SimpleNamespace(id=s.buyer.id))
        assert agreed is not None and "Agreed EULA" in agreed
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            text = tar.extractfile("EULA.md").read().decode()
        assert "EULA.md" in names and "Agreed EULA" in text and "Changed EULA" not in text
        assert s.buyer.username in text


async def test_a_price_review_binds_the_reconfirmed_contract_to_the_charged_total(fluid, world, mails):
    import json
    from webfluid.core.ext import db
    from additives.compliance.models import Agreement
    from additives.ocean.models.purchase import Purchase
    from additives.ocean.services import OfferService, SettlementService
    async with requesting(fluid):
        s = await seed()
        view = (await offer(s))["offers"]["B2C"]
        created = await buy(s, view)
        async with db.async_executor(model=Purchase) as e:
            row = (await e.exec(select(Purchase).where(Purchase.id == created["id"]))).first()
            row.status = "review"
            row.documents = json.dumps({**row.references, "review": {
                "country": "de", "previous_country": "de", "reasons": ["price"], "available": True,
                "total": 12000, "tax": 1916, "currency": "eur", "detected_at": "2026-11-23T00:00:00Z"}})
        state = await SettlementService.reconfirmation(s.buyer, created["id"])
        fresh = state["contract"]
        assert fresh["price"]["basis"] == "gross" and fresh["price"]["total"]["gross"] == 12000
        done = await SettlementService.reconfirm(s.buyer, created["id"], fresh["offer"], fresh["digest"],
                                                 [item["id"] for item in fresh["statements"]])
        assert done["status"] == "paid"
        purchase = await purchase_of(created["id"])
        assert purchase.references["compliance"]["total"]["gross"] == 12000
        concluded = await OfferService.conclude(created["id"])
        assert concluded["status"] == "concluded"
        async with db.async_executor(model=Agreement) as e:
            stored = (await e.exec(select(Agreement).where(Agreement.token == done["agreement"]))).first()
            assert stored.data("facts")["_price"]["total"]["gross"] == 12000


async def test_a_deleted_merchant_informs_the_buyers_of_compliance_purchases(fluid, world, mails):
    from webfluid.core.ext import db
    from additives.ocean.models.notifications import Notification
    from additives.ocean.services import NotificationService
    async with requesting(fluid):
        s = await seed()
        view = (await offer(s))["offers"]["B2C"]
        created = await buy(s, view)
        concluded = await settle(world, created)
        summary = (await purchase_of(created["id"])).references["compliance"]
        assert summary["seller_uid"] == s.seller and summary["provider"]["email"] == "shop@example.invalid"
        async with db.async_executor(model=Notification) as e:
            assert await NotificationService.merchant_deleted(e, s.seller) == 1
        async with db.async_executor(model=Notification) as e:
            assert await NotificationService.merchant_deleted(e, s.seller) == 0
            row = (await e.exec(select(Notification).where(Notification.uid == s.buyer.id))).first()
        assert row.kind == "merchant-deleted" and row.data["licensor"]["name"] == 'Shop "Digital" GmbH'
        assert row.data["licensor"]["phone"] == "+49 30 1234567"
        assert row.data["products"] == [{"name": s.package, "number": concluded["number"],
                                         "target_type": "additive", "target_id": s.package}]

        world.partner = "platform"
        other = await seed()
        bought = await buy(other, (await offer(other))["offers"]["B2C"])
        await settle(world, bought)
        assert (await purchase_of(bought["id"])).references["compliance"]["seller_uid"] is None
        async with db.async_executor(model=Notification) as e:
            assert await NotificationService.merchant_deleted(e, other.seller) == 0


async def legacy_purchase(s) -> int:
    from webfluid.core.ext import db
    from additives.ocean.events.payments import mark_paid
    from additives.ocean.models.purchase import Purchase
    payment_id = int(uuid4().hex[:7], 16)
    async with db.async_executor(model=Purchase) as e:
        purchase = await e.insert(Purchase(s.buyer.id, payment_id, "additive", s.package, 100.0), True)
        purchase_id = purchase.id
    await mark_paid(payment_id)
    stored = await purchase_of(purchase_id)
    assert stored.status == "paid" and stored.agreement is None and stored.key_id is not None
    return purchase_id


async def test_a_legacy_withdrawal_is_received_and_decided_through_compliance(fluid, world, mails):
    from additives.ocean.services import OfferService, WithdrawalService
    async with requesting(fluid):
        s = await seed()
        purchase_id = await legacy_purchase(s)
        declared = await WithdrawalService.declare(s.buyer.id, "additive", s.package, "platform", "Erika Muster",
                                                   "erika@example.invalid", "de")
        assert declared["status"] == "open" and declared["reference"] and declared["receipt_sent"]
        receipts = [entry for entry in mails if entry["to"] == "erika@example.invalid"]
        assert receipts, "the receipt of a legacy purchase goes out through compliance"
        token = await WithdrawalService.legacy_agreement(s.buyer.id, purchase_id)
        linked = await purchase_of(purchase_id)
        assert token and linked.agreement == token and OfferService.legacy(linked)
        assert await OfferService.conclude(purchase_id) is None and await OfferService.unlocked(linked)
        listed = await fluid_withdrawals(token)
        assert [item["reference"] for item in listed] == [declared["reference"]] and not listed[0]["legacy"]
        again = await WithdrawalService.declare(s.buyer.id, "additive", s.package, "platform", "Erika Muster",
                                                "erika@example.invalid", "de")
        assert again["id"] == declared["id"]
        number = WithdrawalService.parse(declared["id"])
        assert (await WithdrawalService.decide(s.seller, number, "deny"))["status"] == "declined"
        assert (await fluid_withdrawals(token))[-1]["status"] == "declined"


async def test_an_unlinked_legacy_withdrawal_still_gets_its_receipt(fluid, world, mails, monkeypatch):
    from unittest.mock import AsyncMock
    from webfluid.core.ext import events
    from additives.compliance.services import NoticeService
    from additives.ocean.services import WithdrawalService
    async with requesting(fluid):
        s = await seed()
        await legacy_purchase(s)
        monkeypatch.setattr(WithdrawalService, "legacy_agreement", AsyncMock(return_value=None))
        declared = await WithdrawalService.declare(s.buyer.id, "additive", s.package, "platform", "Erika Muster",
                                                   "erika@example.invalid", "de")
        assert declared["status"] == "open" and declared["reference"] is None
        await NoticeService.deliver()
        receipt = await events.request("compliance_notice:get",
                                       {"reference": f"ocean:withdrawal-receipt:{declared['id']}"})
        assert receipt["kind"] == "withdrawal_receipt" and receipt["state"] == "sent"
        assert [entry for entry in mails if entry["to"] == "erika@example.invalid"]
        number = WithdrawalService.parse(declared["id"])
        assert (await WithdrawalService.decide(s.seller, number, "deny"))["status"] == "declined"
        decision = await events.request("compliance_notice:get",
                                        {"reference": f"ocean:withdrawal-decision:{declared['id']}:declined"})
        assert decision["kind"] == "withdrawal_decision"
