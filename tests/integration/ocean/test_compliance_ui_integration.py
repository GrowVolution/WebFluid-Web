from fastapi import HTTPException
from sqlalchemy import select
from types import SimpleNamespace
import asyncio, pytest
from purchase_world_integration import buy, fluid_withdrawals, mails, offer, shop as seed, world
from purchase_world import purchase_of, requesting


async def legacy_purchase(s) -> int:
    from uuid import uuid4
    from webfluid.core.ext import db
    from additives.ocean.events.payments import mark_paid
    from additives.ocean.models.purchase import Purchase
    payment_id = int(uuid4().hex[:7], 16)
    async with db.async_executor(model=Purchase) as e:
        purchase = await e.insert(Purchase(s.buyer.id, payment_id, "additive", s.package, 100.0), True)
        purchase_id = purchase.id
    await mark_paid(payment_id)
    return purchase_id


async def test_a_seller_whose_partner_terms_block_new_orders_cannot_sell(fluid, world, mails):
    from additives.ocean.services import OfferService
    async with requesting(fluid):
        s = await seed()
        view = (await offer(s))["offers"]["B2C"]
        assert world.partner_calls[-1] == {"uid": s.seller, "role": "merchant"}
        world.partner_state = {"state": "required", "blocks_new_orders": True}
        refused = await offer(s)
        assert refused["available"] is False and refused["offers"] == {}
        assert refused["reasons"] == {"B2C": ["SELLER_TERMS_PENDING"]}
        with pytest.raises(HTTPException) as blocked:
            await buy(s, view)
        assert blocked.value.status_code == 409
        assert blocked.value.detail == {"code": "CONTRACT_UNAVAILABLE", "reasons": ["SELLER_TERMS_PENDING"]}
        assert world.created == []
        world.partner_state = HTTPException(status_code=404, detail="PARTNER_ROLE_UNKNOWN")
        assert (await offer(s))["reasons"]["B2C"] == ["SELLER_TERMS_PENDING"]

        from webfluid.core.ext import db
        from additives.ocean.models.purchase import Purchase
        from additives.ocean.services import LicensingService, TargetService
        async with db.async_executor(model=Purchase) as e:
            target = await TargetService.get(e, "additive", s.package)
            quote = await LicensingService.quote(e, s.buyer.id, "additive", s.package, target)
            kept, _ = await OfferService.offers(e, s.buyer, "additive", target, quote, "de", "B2C", gate=False)
        assert kept["B2C"]["available"]

        world.partner_state = {"state": "accepted", "blocks_new_orders": False}
        created = await buy(s, (await offer(s))["offers"]["B2C"])
        assert created["url"].startswith("/stripe/pay/") and len(world.created) == 1

        world.partner, calls = "platform", len(world.partner_calls)
        world.partner_state = {"state": "required", "blocks_new_orders": True}
        other = await seed()
        assert (await offer(other))["available"] and len(world.partner_calls) == calls


async def test_a_double_submitted_order_creates_one_payment(fluid, world, mails):
    async with requesting(fluid):
        s = await seed()
        view = (await offer(s))["offers"]["B2C"]
        results = await asyncio.gather(buy(s, view), buy(s, view), return_exceptions=True)
        created = [item for item in results if isinstance(item, dict)]
        refused = [item for item in results if isinstance(item, HTTPException)]
        assert len(world.created) == 1 and created
        assert [item.detail for item in refused if item.detail not in ("PAYMENT_IN_PROGRESS", "OFFER_EXPIRED")] == []
        assert len({item["id"] for item in created}) == 1
        again = await buy(s, view)
        assert again["id"] == created[0]["id"] and len(world.created) == 1


async def test_list_prices_are_compliance_estimates(fluid, world):
    from additives.ocean.services import PriceService
    async with requesting(fluid, "DE"):
        s = await seed()
        seller = {"uid": s.seller, "account_type": "individual"}
        items = [{"price": 100.0, "list_price": 120.0, "seller": seller}, {"price": 0, "seller": seller}]
        tax = await PriceService.annotate(items)
        assert tax["available"] and tax["source"] == "location" and tax["quality"] == "estimate"
        assert (items[0]["gross_price"], items[0]["gross_list_price"]) == (119.0, 142.8)
        assert items[0]["tax_amount"] == 19.0 and items[0]["tax_behavior"] == "exclusive"
        assert items[1]["gross_price"] == 0 and all("seller" not in item for item in items)
        world.behavior = "inclusive"
        mine = [{"price": 119.0, "seller": seller}]
        tax = await PriceService.annotate(mine, s.buyer.id)
        assert tax["source"] == "account" and tax["country"] == "DE" and mine[0]["gross_price"] == 119.0


async def test_legacy_purchases_link_their_imported_agreement(fluid, world, mails):
    from webfluid.core.ext import events
    from additives.ocean.api.v1.contracts import confirmation_request
    from additives.ocean.services import ComplianceService, OfferService, ParticipationService
    async with requesting(fluid):
        s = await seed()
        purchase_id = await legacy_purchase(s)
        summary = await ComplianceService.import_legacy(("purchase", "agreement"), s.buyer.id)
        assert summary["agreement"]["done"] == 1
        purchase = await purchase_of(purchase_id)
        token = (await ComplianceService.outcome("agreement", f"purchase:{purchase_id}"))["agreement"]
        assert purchase.agreement == token and OfferService.legacy(purchase) and purchase.documents is None
        from webfluid.core.ext import db
        from sqlalchemy import update
        from additives.ocean.models.purchase import Purchase
        async with db.async_executor(model=Purchase) as e:
            await e.exec(update(Purchase).where(Purchase.id == purchase_id).values(agreement=None), scalars=False)
        assert (await ComplianceService.import_legacy(("agreement",), s.buyer.id))["agreement"]["linked"] == 1
        assert (await ComplianceService.import_legacy(("agreement",), s.buyer.id))["agreement"]["linked"] == 0
        purchase = await purchase_of(purchase_id)
        assert purchase.agreement == token
        assert await OfferService.conclude(purchase_id) is None and await OfferService.unlocked(purchase)
        audit = await ParticipationService.audit({"version": 1})
        assert not [item for item in audit["items"] if item["reference"] == f"purchase:{purchase_id}"]
        allowed = await events.request("ocean_compliance:authorize", {
            "version": 1, "uid": s.seller, "action": "agreement.read", "scope": {"agreement": token}})
        assert allowed["allowed"] is True
        assert await ComplianceService.keeps(s.seller, f"agreement:{token}")
        assert not await ComplianceService.keeps(s.buyer.id, f"agreement:{token}")
        answer = await confirmation_request(purchase_id, SimpleNamespace(id=s.buyer.id))
        assert answer == {"sent": False, "resent": False, "reason": "CONFIRMATION_UNAVAILABLE"}
        from additives.ocean.services import BuyerService
        async with db.async_executor(model=Purchase) as e:
            documents = await BuyerService.documents(e, SimpleNamespace(id=s.buyer.id, username="buyer"),
                                                     purchase_id)
        assert documents["agreement"]["agreement"] == token and documents["agreement"]["legacy"] is True


async def test_a_withdrawal_declared_without_an_agreement_is_linked_once_one_exists(fluid, world, mails,
                                                                                   monkeypatch):
    from unittest.mock import AsyncMock
    from webfluid.core.ext import db
    from additives.ocean.models.withdrawals import Withdrawal
    from additives.ocean.services import ComplianceService, WithdrawalService
    async with requesting(fluid):
        await ComplianceService.import_legacy(("template",))
        s = await seed()
        purchase_id = await legacy_purchase(s)
        monkeypatch.setattr(WithdrawalService, "legacy_agreement", AsyncMock(return_value=None))
        declared = await WithdrawalService.declare(s.buyer.id, "additive", s.package, "platform", "Erika Muster",
                                                   "erika@example.invalid", "de")
        assert declared["reference"] is None
        monkeypatch.undo()
        summary = await ComplianceService.import_legacy(("agreement", "withdrawal"), s.buyer.id)
        assert summary["withdrawal"]["done"] == 1
        number = WithdrawalService.parse(declared["id"])
        async with db.async_executor(model=Withdrawal) as e:
            row = (await e.exec(select(Withdrawal).where(Withdrawal.id == number))).first()
            reference = row.reference
        assert reference == f"ocean:withdrawal:{number}"
        token = (await purchase_of(purchase_id)).agreement
        listed = await fluid_withdrawals(token)
        assert [(item["reference"], item["status"], item["legacy"]) for item in listed] == [
            (reference, "declared", True)]
        assert (await WithdrawalService.decide(s.seller, number, "deny"))["status"] == "declined"
        assert (await fluid_withdrawals(token))[0]["status"] == "declined"
        assert (await ComplianceService.import_legacy(("withdrawal",), s.buyer.id))["withdrawal"]["done"] == 0


async def test_the_package_page_hands_the_contract_to_compliance(fluid, world, mails, monkeypatch):
    from unittest.mock import AsyncMock
    from webfluid.core.context import FluidContext
    from webfluid.core.ext import db
    from webfluid.extensions.security.models import User
    from additives.ocean.services import OfferService, PublicService, public
    from purchase_world_integration import settle
    monkeypatch.setattr(public, "_payment_state", AsyncMock(return_value={"can_pay": True, "stripe_app_url": None}))
    async with requesting(fluid):
        s = await seed()
        created = await buy(s, (await offer(s))["offers"]["B2C"])
        await settle(world, created)

    async def page():
        async with db.async_executor(model=User) as e:
            user = (await e.exec(select(User).where(User.id == s.buyer.id))).first()
            view = await PublicService.package_view(e, "additives", s.package, "additive", user)
            with FluidContext(fluid):
                html = await fluid.render("ocean/public/_item.html", user=user, item=view, ptype="additive")
        return view, html

    view, html = await page()
    assert view["confirmation_pending"] is False and "requires_waiver" not in view
    assert f'data-agreement="{created["agreement"]}"' in html and 'data-confirmation-pending="false"' in html
    assert f'data-purchase="{created["id"]}"' in html and "data-requires-waiver" not in html
    monkeypatch.setattr(OfferService, "confirmation", AsyncMock(return_value={
        "unlocked": False, "required": True, "state": "queued", "sent_at": None, "resendable": False, "notice": None}))
    view, html = await page()
    assert view["confirmation_pending"] is True and 'data-confirmation-pending="true"' in html
    assert view["confirmation_resendable"] is False and "data-resend-confirmation" not in html
