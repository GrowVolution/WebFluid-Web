from fastapi import HTTPException
from sqlalchemy import select
from unittest.mock import AsyncMock
from uuid import uuid4
import pytest
from purchase_world_integration import buy, mails, offer, shop, world
from purchase_world import requesting


async def test_changed_price_cancels_old_checkout_before_creating_new_one(fluid, world, mails, monkeypatch):
    from webfluid.core.ext import db
    from additives.ocean.models.purchase import Purchase
    from additives.ocean.services import DiscountService
    async with requesting(fluid):
        s = await shop(19.99)
        payment_id = int(uuid4().hex[:7], 16)
        async with db.async_executor(model=Purchase) as e:
            await e.insert(Purchase(s.buyer.id, payment_id, "additive", s.package, 19.99, country="de"))
        monkeypatch.setattr(DiscountService, "quote", AsyncMock(return_value=9.99))
        world.link = "open"
        view = (await offer(s))["offers"]["B2C"]
        with pytest.raises(HTTPException) as unconfirmed:
            await buy(s, {**view, "offer": None})
        assert unconfirmed.value.detail == "CONTRACT_CONFIRMATION_REQUIRED" and world.cancelled == []
        with pytest.raises(HTTPException) as changed:
            await buy(s, {**view, "digest": "a" * 64})
        assert changed.value.detail == "CONTRACT_CHANGED" and world.created == []
        result = await buy(s, view)
        assert world.cancelled == [payment_id] and result["url"].startswith("/stripe/pay/")
        assert world.created[-1]["line_items"][0]["amount"] == 9.99
        assert world.created[-1]["b2c_only"] is True and world.created[-1]["b2b_only"] is False
        async with db.async_executor(model=Purchase) as e:
            stored = (await e.exec(select(Purchase).where(Purchase.payment_id == result["payment_id"]))).first()
            old = (await e.exec(select(Purchase).where(Purchase.payment_id == payment_id))).first()
            assert (stored.country, stored.audience, stored.amount) == ("de", "B2C", 9.99)
            assert stored.references["compliance"]["digest"] == view["digest"] and old.status == "failed"


async def test_processing_old_checkout_does_not_create_second_payment(fluid, world, mails, monkeypatch):
    from webfluid.core.ext import db
    from additives.ocean.models.purchase import Purchase
    from additives.ocean.services import DiscountService
    async with requesting(fluid):
        s = await shop(19.99)
        payment_id = int(uuid4().hex[:7], 16)
        async with db.async_executor(model=Purchase) as e:
            await e.insert(Purchase(s.buyer.id, payment_id, "additive", s.package, 19.99, country="de"))
        monkeypatch.setattr(DiscountService, "quote", AsyncMock(return_value=9.99))
        world.link, world.cancel = "open", HTTPException(status_code=409, detail="PAYMENT_IN_PROGRESS")
        view = (await offer(s))["offers"]["B2C"]
        with pytest.raises(HTTPException) as pending:
            await buy(s, view)
        assert pending.value.detail == "PAYMENT_IN_PROGRESS"
        assert world.cancelled == [payment_id] and world.created == []
