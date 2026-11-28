from fastapi import HTTPException
from sqlalchemy import select
from types import SimpleNamespace
import pytest
from purchase_world_integration import buy, mails, offer, shop, world
from purchase_world import requesting


async def test_payment_reuse_confirmation_and_idempotent_license(fluid, world, mails):
    from webfluid.core.ext import db
    from additives.ocean.api.v1 import purchases
    from additives.ocean.events import payments
    from additives.ocean.models.license import LicenseKey
    async with requesting(fluid):
        s = await shop(12.0)
        world.link = "open"
        view = (await offer(s))["offers"]["B2C"]
        first = await buy(s, view)
        again = await buy(s, view)
        assert again["id"] == first["id"] and again["payment_id"] == first["payment_id"]
        assert len(world.created) == 1 and world.cancelled == []
        result = await purchases.confirm_request(first["id"], s.buyer)
        assert result["key"] is None and result["agreement"] == first["agreement"]
        world.link = "paid"
        result = await purchases.confirm_request(first["id"], s.buyer)
        assert result["status"] == "paid" and result["key"]
        assert (await purchases.confirm_request(first["id"], s.buyer))["key"] == result["key"]
        await payments.mark_paid(first["payment_id"])
        await payments._mark_failed(first["payment_id"])
        async with db.async_executor(model=LicenseKey) as e:
            keys = (await e.exec(select(LicenseKey).where(LicenseKey.uid == s.buyer.id))).all()
            assert len(keys) == 1
        assert (await purchases.confirm_request(first["id"], s.buyer))["status"] == "paid"
        with pytest.raises(HTTPException) as error:
            await purchases.confirm_request(first["id"], SimpleNamespace(id=s.buyer.id + 10000))
        assert error.value.status_code == 404
