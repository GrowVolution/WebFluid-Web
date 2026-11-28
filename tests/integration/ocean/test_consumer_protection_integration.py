from fastapi import HTTPException
from sqlalchemy import select
from unittest.mock import AsyncMock
import pytest
from purchase_world import answer, requesting
from purchase_world_integration import buy, mails, offer, settle as compliance_settle, shop, until, world
from test_consumer_protection import eligibility, key_of, paused, purchase_row


async def package_release(package_id: str):
    from webfluid.core.ext import db
    from additives.ocean.models.additive import Additive
    async with db.async_executor(model=Additive) as e:
        package = (await e.exec(select(Additive).where(Additive.id == package_id))).first()
        return package.releases[0]


async def test_accepting_refunds_the_payment_and_revokes_the_license(fluid, world, mails):
    from additives.compliance.services import RefundService
    from additives.ocean.services import WithdrawalService
    async with requesting(fluid):
        s = await shop()
        view = (await offer(s))["offers"]["B2C"]
        created = await buy(s, view)
        await compliance_settle(world, created)
        assert await key_of(s.buyer.id, s.package) is not None
        declared = await WithdrawalService.declare(s.buyer.id, "additive", s.package, "platform", "Erika Muster",
                                                   "erika@example.invalid", "de")
        number = WithdrawalService.parse(declared["id"])
        accepted = await WithdrawalService.decide(s.seller, number, "accept")
        assert (accepted["status"], accepted["refund_status"]) in (("accepted", "refunding"), ("refunded", "refunded"))
        await RefundService.drain()

        async def revoked():
            return (await purchase_row(created["id"])).status == "refunded"

        assert await until(revoked)
        assert await key_of(s.buyer.id, s.package) is None
        assert await eligibility(s.buyer.id, s.package) is None
        with pytest.raises(HTTPException) as exc:
            await WithdrawalService.declare(s.buyer.id, "additive", s.package, "platform", "Erika Muster",
                                            "erika@example.invalid", "de")
        assert exc.value.status_code == 404


async def test_a_failed_refund_keeps_the_pause_and_can_be_retried(fluid, world, mails, monkeypatch):
    from unittest.mock import AsyncMock
    from webfluid.core.ext import db
    from additives.compliance.services import RefundService
    from additives.ocean.models.withdrawals import Withdrawal
    from additives.ocean.services import WithdrawalService
    from additives.stripe.services import StripeService
    async with requesting(fluid):
        s = await shop()
        view = (await offer(s))["offers"]["B2C"]
        created = await buy(s, view)
        await compliance_settle(world, created)
        released = (await package_release(s.package)).release_date
        declared = await WithdrawalService.declare(s.buyer.id, "additive", s.package, "platform", "Erika Muster",
                                                   "erika@example.invalid", "de")
        number = WithdrawalService.parse(declared["id"])
        working = StripeService.payments.retrieve_intent_on
        monkeypatch.setattr(StripeService.payments, "retrieve_intent_on", AsyncMock(
            side_effect=lambda intent_id, options=None, expand=None: answer(id=intent_id, status="processing")))
        failed = await WithdrawalService.decide(s.seller, number, "accept")
        assert (failed["status"], failed["refund_status"]) == ("accepted", "failed")
        assert await paused(s.buyer.id, s.package, released)
        assert world.refunds == []
        async with db.async_executor(model=Withdrawal) as e:
            withdrawal = await WithdrawalService.get(e, number, s.seller)
            assert (await WithdrawalService.describe(e, withdrawal, s.seller))["can_accept"] is True
        monkeypatch.setattr(StripeService.payments, "retrieve_intent_on", working)
        retried = await WithdrawalService.decide(s.seller, number, "accept")
        assert retried["refund_status"] in ("refunding", "refunded")
        await RefundService.drain()

        async def refunded():
            return (await purchase_row(created["id"])).status == "refunded"

        assert await until(refunded) and len(world.refunds) == 1
