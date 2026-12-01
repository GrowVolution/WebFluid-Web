from fastapi import HTTPException
from sqlalchemy import select
from pathlib import Path
import json, pytest
from purchase_world_integration import buy, fluid_withdrawals, mails, offer, settle, shop as seed, world
from purchase_world import purchase_of, requesting
from test_compliance_gaps import SOURCE


def _lower(name: str, found: list[str]) -> list[str]:
    manifest = json.loads((SOURCE.parent / name / "manifest.json").read_text(encoding="utf-8"))
    for required in manifest.get("requires", {}).get("additives") or {}:
        if required not in found: _lower(required, found)
    if name not in found: found.append(name)
    return found


def _declared() -> dict[str, set]:
    import webfluid
    found = {"framework": set(json.loads((Path(webfluid.__file__).parent / "fluid" / "i18n" / "default.json")
                                         .read_text(encoding="utf-8")))}
    for name in _lower(SOURCE.name, []):
        if name == SOURCE.name: continue
        path = SOURCE.parent / name / "i18n" / "default.json"
        if path.exists(): found[name] = set(json.loads(path.read_text(encoding="utf-8")))
    return found


async def _legacy(s) -> int:
    from uuid import uuid4
    from webfluid.core.ext import db
    from additives.ocean.events.payments import mark_paid
    from additives.ocean.models.purchase import Purchase
    payment_id = int(uuid4().hex[:7], 16)
    async with db.async_executor(model=Purchase) as e:
        purchase_id = (await e.insert(Purchase(s.buyer.id, payment_id, "additive", s.package, 100.0), True)).id
    await mark_paid(payment_id)
    return purchase_id


def test_ocean_declares_no_key_of_a_lower_contract():
    import re
    own = json.loads((SOURCE / "i18n" / "default.json").read_text(encoding="utf-8"))
    lower = _declared()
    assert {"compliance", "stripe", "stripe-connect", "users", "auth"} <= set(lower)
    clashes = {key: sorted(name for name, keys in lower.items() if key in keys) for key in own
               if any(key in keys for keys in lower.values())}
    assert clashes == {}
    gone = ("OCEAN_WAIVER_", "OCEAN_CHECKOUT_TAX", "OCEAN_CHECKOUT_EULA", "OCEAN_CHECKOUT_SCROLL", "SALES_ARCHIVE_",
            "CONTRACTS_PLATFORM_DEFAULT", "CONTRACTS_PICK", "WAIVER_", "OCEAN_TAX_INCLUDED")
    assert [key for key in own if key.startswith(gone)] == []
    assert "SALES_REASON_WITHDRAWAL_OPEN" in own and "WITHDRAWAL_OPEN" not in own and "OCEAN_CREATING" in own
    known = set(own).union(*lower.values())
    used = re.compile(r'''(?:\b_|t\._)\(\s*["']([A-Z][A-Z0-9_]*[A-Z0-9])["']''')
    missing = set()
    for folder, pattern in (("templates", "*.html"), ("frontend/src", "*.svelte"), ("frontend/src", "*.ts"),
                            ("static/js", "*.js"), ("extract", "*.html"), ("extract", "*.js")):
        for path in (SOURCE / folder).rglob(pattern):
            missing |= {(path.name, key) for key in used.findall(path.read_text(encoding="utf-8")) if key not in known}
    assert missing == set()


async def test_a_legacy_purchase_without_a_document_offers_no_pdf(fluid, world, mails):
    from webfluid.core.ext import db
    from fastapi.responses import RedirectResponse
    from additives.ocean.api.v1.buyer import contract_request
    from additives.ocean.models.purchase import Purchase
    from additives.ocean.services import BuyerService, ComplianceService
    async with requesting(fluid):
        s = await seed()
        legacy = await _legacy(s)
        await ComplianceService.import_legacy(("purchase", "agreement"), s.buyer.id)
        purchase = await purchase_of(legacy)
        view = BuyerService.agreement(purchase)
        assert view["legacy"] is True and view["document"] is False and view["pdf"] is None
        async with db.async_executor(model=Purchase) as e:
            overview = await BuyerService.overview(e, s.buyer.id)
        entry = next(item for item in overview["purchases"] if item["id"] == legacy)
        assert entry["contract"]["document"] is False and entry["contract"]["agreement"] == purchase.agreement
        with pytest.raises(HTTPException) as missing:
            await contract_request(legacy, s.buyer)
        assert (missing.value.status_code, missing.value.detail) == (404, "UNKNOWN_DOCUMENT")

        t = await seed()
        created = await buy(t, (await offer(t))["offers"]["B2C"])
        await settle(world, created)
        current = BuyerService.agreement(await purchase_of(created["id"]))
        assert current["document"] is True and current["pdf"].endswith(f"/agreements/{created['agreement']}/pdf")
        redirected = await contract_request(created["id"], t.buyer)
        assert isinstance(redirected, RedirectResponse) and redirected.status_code == 307
        assert redirected.headers["location"] == current["pdf"]

    shell = (SOURCE / "frontend" / "src" / "lib" / "buyer" / "BuyerShell.svelte").read_text(encoding="utf-8")
    assert "{#if entry.contract?.document}" in shell


async def test_the_confirmation_resend_says_what_happened(fluid, world, mails, monkeypatch):
    from webfluid.core.context import FluidContext
    from webfluid.core.ext import db, mail
    from webfluid.extensions.security.models import User
    from additives.ocean.api.v1.contracts import confirmation_request
    from additives.ocean.api.v1.download import waiver_prompt_request
    from additives.ocean.services import OfferService, PublicService, public
    from unittest.mock import AsyncMock
    monkeypatch.setattr(public, "_payment_state", AsyncMock(return_value={"can_pay": True, "stripe_app_url": None}))

    async def refused(**kwargs):
        raise ConnectionError("SMTP down")

    async def page(s):
        async with db.async_executor(model=User) as e:
            user = (await e.exec(select(User).where(User.id == s.buyer.id))).first()
            view = await PublicService.package_view(e, "additives", s.package, "additive", user)
            with FluidContext(fluid):
                html = await fluid.render("ocean/public/_item.html", user=user, item=view, ptype="additive")
        return view, html

    async with requesting(fluid):
        s = await seed()
        created = await buy(s, (await offer(s))["offers"]["B2C"])
        await settle(world, created)
        sent = await confirmation_request(created["id"], s.buyer)
        assert (sent["sent"], sent["resent"], sent["reason"], sent["state"]) == (
            True, False, "CONFIRMATION_ALREADY_SENT", "sent")
        assert sent["sent_at"]

        other = await seed()
        monkeypatch.setattr(mail, "asend", refused)
        failed = await buy(other, (await offer(other))["offers"]["B2C"])
        await settle(world, failed)
        state = await OfferService.confirmation(await purchase_of(failed["id"]))
        assert (state["unlocked"], state["state"], state["resendable"]) == (False, "failed", True)
        prompt = await waiver_prompt_request("additives", other.package, other.buyer)
        assert prompt["unlocked"] is False and prompt["resendable"] is True

    view, html = await page(other)
    assert view["confirmation_pending"] is True and view["confirmation_resendable"] is True
    assert f'data-resend-confirmation="{failed["id"]}"' in html
    view, html = await page(s)
    assert view["confirmation_resendable"] is False and "data-resend-confirmation" not in html

    async with requesting(fluid):
        monkeypatch.setattr(mail, "asend", AsyncMock())
        resent = await confirmation_request(failed["id"], other.buyer)
        assert (resent["sent"], resent["resent"], resent["state"]) == (False, True, "queued")
        queued = await confirmation_request(failed["id"], other.buyer)
        assert (queued["sent"], queued["resent"], queued["reason"]) == (False, False, "CONFIRMATION_QUEUED")

    script = (SOURCE / "static" / "js" / "public.js").read_text(encoding="utf-8")
    assert "waiver_resen" not in script and "resendResult" in script and "CONFIRMATION_ALREADY_SENT" in script
    assert "state.resendable" in script and 'id="ocConfirmationResend" hidden' in (
        SOURCE / "templates" / "public" / "base.html").read_text(encoding="utf-8")


async def test_list_hints_state_what_compliance_quoted(fluid, world, monkeypatch):
    from webfluid.core.context import FluidContext
    from webfluid.core.ext import babel, db
    from webfluid.extensions.security.models import User
    from additives.ocean.services import PriceService, PublicService, public
    from additives.stripe.services import StripeService, TaxEstimateService
    from purchase_world import answer
    from unittest.mock import AsyncMock
    monkeypatch.setattr(public, "_payment_state", AsyncMock(return_value={"can_pay": True, "stripe_app_url": None}))
    async with requesting(fluid, "DE"):
        s = await seed()
        seller = {"uid": s.seller, "account_type": "individual"}
        for behavior in ("exclusive", "inclusive"):
            world.behavior = behavior
            items = [{"price": 100.0, "seller": seller}]
            tax = await PriceService.annotate(items)
            assert tax["statement"] == {"kind": "included", "key": "COMPLIANCE_PRICE_INCL_VAT",
                                        "short_key": "COMPLIANCE_PRICE_INCL_VAT_SHORT"}

        def untaxed(params, options=None):
            return answer(line_items={"data": [{"reference": line["reference"], "amount": line["amount"],
                                                "amount_tax": 0, "tax_breakdown": []}
                                               for line in params["line_items"]]})

        monkeypatch.setattr(StripeService.tax, "calculate", AsyncMock(side_effect=untaxed))
        monkeypatch.setattr(TaxEstimateService, "ttl", 0)
        items = [{"price": 100.0, "seller": seller}]
        tax = await PriceService.annotate(items)
        assert tax["statement"]["kind"] == "none" and tax["statement"]["key"] == "COMPLIANCE_PRICE_NO_VAT"
        assert items[0]["gross_price"] == 100.0

    async with db.async_executor(model=User) as e:
        user = (await e.exec(select(User).where(User.id == s.buyer.id))).first()
        view = await PublicService.package_view(e, "additives", s.package, "additive", user)
        with FluidContext(fluid):
            html = await fluid.render("ocean/public/_item.html", user=user, item=view, ptype="additive")
            expected = babel.gettext("COMPLIANCE_PRICE_NO_VAT")
            reverse = babel.gettext("OCEAN_TAX_REVERSE")
    assert view["tax"]["statement"]["kind"] == "none" and expected in html and expected != "COMPLIANCE_PRICE_NO_VAT"
    assert reverse not in html and "COMPLIANCE_PRICE" not in html


async def test_a_withdrawal_names_the_purchase_it_withdraws(fluid, world, mails):
    from additives.ocean.api.v1.withdrawals import create_request
    from additives.ocean.schemas.v1 import WithdrawalCreate
    from additives.ocean.services import WithdrawalService
    async with requesting(fluid):
        s, other = await seed(), await seed()
        created = await buy(s, (await offer(s))["offers"]["B2C"])
        await settle(world, created)
        foreign = await buy(other, (await offer(other))["offers"]["B2C"])
        contact = {"name": "Erika Muster", "email": "erika@example.invalid"}
        for wrong in ({"purchase_id": created["id"] + 10_000}, {"agreement": foreign["agreement"]},
                      {"agreement": created["agreement"], "purchase_id": foreign["id"]}):
            with pytest.raises(HTTPException) as refused:
                await WithdrawalService.declare(s.buyer.id, "additive", s.package, "platform", locale="de",
                                                **contact, **wrong)
            assert (refused.value.status_code, refused.value.detail) == (409, "WITHDRAWAL_TARGET_MISMATCH")
        assert await fluid_withdrawals(created["agreement"]) == []

        named = await create_request(WithdrawalCreate(target_type="additive", target_id=s.package, **contact,
                                                      agreement=created["agreement"],
                                                      purchase_id=created["id"]), s.buyer)
        plain = await create_request(WithdrawalCreate(target_type="additive", target_id=s.package, **contact),
                                     s.buyer)
        assert named["id"] == plain["id"] and named["status"] == "open"
        assert len(await fluid_withdrawals(created["agreement"])) == 1
    with pytest.raises(ValueError):
        WithdrawalCreate(target_type="additive", target_id=s.package, purchase_id=0)

    script = (SOURCE / "static" / "js" / "public.js").read_text(encoding="utf-8")
    assert "purchase_id: withdrawPurchase" in script
    assert 'data-purchase="{{ state.purchase_id' in (SOURCE / "templates" / "public" / "_macros.html").read_text(
        encoding="utf-8")


async def test_one_agreement_is_bound_to_one_purchase(fluid, world, mails, monkeypatch):
    from sqlalchemy.exc import IntegrityError
    from webfluid.core.ext import db
    from additives.ocean.api.v1 import purchases
    from additives.ocean.models.purchase import Purchase
    assert any(index.unique and list(index.columns.keys()) == ["agreement"]
               for index in Purchase.__table__.indexes)
    calls, original, bound = [], purchases._pay, purchases._bound

    async def recorded(*args):
        calls.append(args)
        return await original(*args)

    monkeypatch.setattr(purchases, "_pay", recorded)
    async with requesting(fluid):
        s = await seed()
        created = await buy(s, (await offer(s))["offers"]["B2C"])
        assert world.created[-1]["role"] == "merchant" and world.created[-1]["account_id"] == "acct_seller"
        skipped = []

        async def unbound(*args):
            if not skipped:
                skipped.append(True)
                return None
            return await bound(*args)

        monkeypatch.setattr(purchases, "_bound", unbound)
        again = await original(*calls[0])
        assert again["id"] == created["id"] and len(world.created) == 2
        assert world.cancelled == [max(world.payments)]
        async with db.async_executor(model=Purchase) as e:
            rows = (await e.exec(select(Purchase).where(Purchase.agreement == created["agreement"]))).all()
        assert [row.id for row in rows] == [created["id"]]
        with pytest.raises(IntegrityError):
            async with db.async_executor(model=Purchase) as e:
                duplicate = Purchase(s.buyer.id, 987_654_321, "additive", s.package, 1.0,
                                     agreement=created["agreement"])
                await e.insert(duplicate, True)
