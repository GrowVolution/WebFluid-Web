from sqlalchemy import select
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4
import asyncio, json, pytest
from purchase_world import answer


PASSWORD = "Sup3r-Secret!pass"
LEGAL = {"name": "Shop \"Digital\" GmbH", "email": "shop@example.invalid", "phone": "+49 30 1234567",
         "address": {"line1": "Hauptstraße 2", "postal_code": "20095", "city": "Hamburg", "country": "DE"},
         "country": "DE", "partner": "seller", "mode": "direct"}


def calculation(params, options=None):
    items = []
    for line in params["line_items"]:
        amount = line["amount"]
        tax = amount - amount * 100 // 119 if line["tax_behavior"] == "inclusive" else amount * 19 // 100
        items.append({"reference": line["reference"], "amount": amount, "amount_tax": tax,
                      "tax_breakdown": [{"tax_rate_details": {"percentage_decimal": "19.0"}}]})
    return answer(line_items={"data": items})


class World:
    def __init__(self):
        self.partner, self.behavior, self.billing, self.paid_in = "seller", "exclusive", "DE", "DE"
        self.region = None
        self.enrolled, self.payments, self.created, self.link = True, {}, [], "paid"
        self.cancelled, self.cancel = [], {"status": "failed", "cancelled": True}
        self.charge = {"id": "ch_1", "amount": 0, "amount_refunded": 0}
        self.refunds = []
        self.partner_state = {"state": "accepted", "blocks_new_orders": False}
        self.partner_calls = []


@pytest.fixture
def mails(monkeypatch):
    from webfluid.core.ext import mail
    sent = []

    async def send(**kwargs):
        sent.append(kwargs)

    monkeypatch.setattr(mail, "asend", send)
    return sent


@pytest.fixture
def world(fluid, monkeypatch):
    from webfluid.core.ext import db, events
    from additives.ocean.events import contracts
    from additives.ocean.services import OfferService
    from additives.stripe.models.stripe import Payment
    from additives.stripe.services import StripeService, TaxEstimateService
    from additives.stripe.services.provider.tax import ProviderTax
    state = World()
    codes = {"ocean.package.b2c": "txcd_10202000", "ocean.package.b2b": "txcd_10202003"}
    monkeypatch.setattr(ProviderTax, "tax_codes", codes)
    monkeypatch.setattr(OfferService, "tax_codes", codes)
    monkeypatch.setattr(StripeService.tax, "calculate", AsyncMock(side_effect=calculation))
    monkeypatch.setattr(TaxEstimateService, "billing_address", AsyncMock(return_value=None))
    monkeypatch.setattr(contracts, "_later", lambda *args: None)
    monkeypatch.setattr(StripeService.payments, "retrieve_intent_on", AsyncMock(
        side_effect=lambda intent_id, options=None, expand=None: answer(
            id=intent_id, status="succeeded", currency="eur", latest_charge=dict(state.charge))))
    monkeypatch.setattr(StripeService.refunds, "list_for", AsyncMock(
        side_effect=lambda intent_id, options=None: list(state.refunds)))

    def refund(params, options=None):
        amount = params.get("amount") or state.charge["amount"] - state.charge["amount_refunded"]
        made = {"id": f"re_{uuid4().hex[:8]}", "status": "succeeded", "amount": amount,
                "metadata": params["metadata"]}
        state.refunds.append(made)
        state.charge["amount_refunded"] += amount
        return answer(**made)

    monkeypatch.setattr(StripeService.refunds, "create", AsyncMock(side_effect=refund))

    def platform(seller) -> bool:
        return state.partner == "platform" or (isinstance(seller, dict) and seller.get("platform") is True)

    async def terms(data):
        shared = platform(data)
        return {"mode": "platform" if isinstance(data, dict) and data.get("platform") else
                ("destination" if shared else "direct"), "partner": "platform" if shared else "seller",
                "operator": "GrowVolution e.V.", "tax_behavior": state.behavior}

    async def seller_context(data):
        if platform(data.get("seller")): return {"version": 1, "account_id": None, "mode": "platform",
                                                 "partner": "platform"}
        if not state.enrolled: return {"version": 1, "account_id": None, "mode": "direct", "partner": "seller",
                                       "available": False, "reason": "SELLER_NOT_ENROLLED"}
        return {"version": 1, "account_id": "acct_seller", "mode": "direct", "partner": "seller"}

    async def create(data):
        async with db.async_executor(model=Payment) as e:
            total = sum(item["amount"] * item.get("quantity", 1) for item in data["line_items"])
            payment = Payment(data["uid"], data["line_items"][0]["name"], total, data["line_items"][0]["currency"],
                              config=json.dumps({"line_items": data["line_items"]}))
            payment.intent_id = f"pi_{uuid4().hex[:10]}"
            payment = await e.insert(payment, True)
            payment_id = payment.id
        state.created.append(data)
        state.payments[payment_id] = data
        return {"id": payment_id, "url": f"/stripe/pay/{payment_id}", "reference": {"id": str(payment_id)}}

    async def link(payment_id):
        return {"status": state.link, "url": f"/stripe/pay/{payment_id}"}

    async def cancel(data):
        state.cancelled.append(data["payment_id"])
        if isinstance(state.cancel, Exception): raise state.cancel
        return {"id": data["payment_id"], **state.cancel}

    async def documents(data):
        lines = state.payments.get(data["payment_id"], {}).get("line_items") or []
        net = sum(round(item["amount"] * 100) for item in lines)
        tax = net * 19 // 100 if lines and lines[0].get("tax_behavior") == "exclusive" else 0
        return {"customer": {"name": "Erika Muster", "address": {"country": state.paid_in}},
                "amount_total": net + tax, "amount_tax": tax, "currency": "eur"}

    async def partner_state(data):
        state.partner_calls.append(data)
        if isinstance(state.partner_state, Exception): raise state.partner_state
        return {"version": 1, "role": data.get("role"), "service": "digital_content", "mor": "partner",
                "relationship": dict(state.partner_state),
                "enrollable": state.partner_state.get("blocks_new_orders") is False}

    fakes = {
        "stripe-connect_charge-terms": terms,
        "stripe-connect_partner:state": partner_state,
        "stripe-connect_merchant:legal": AsyncMock(return_value=dict(LEGAL)),
        "stripe-connect_merchant-account": AsyncMock(return_value={"enrolled": True, "onboarded": True,
                                                                   "account_id": "acct_seller"}),
        "stripe_account:buyer": AsyncMock(side_effect=lambda data: {"account_type": "individual",
                                                                    "country": state.billing,
                                                                    "region": state.region,
                                                                    "name": "Erika Muster"}),
        "stripe_payment:allowed": AsyncMock(return_value={"can_pay": True}),
        "stripe_hook:seller-context": seller_context,
        "stripe-connect_payment:create": create, "stripe_payment:create": create,
        "stripe_payment:link": link, "stripe_payment:documents": documents, "stripe_payment:cancel": cancel
    }
    registry = events._queries._queries
    saved = {name: list(registry[name]["handlers"]) for name in fakes if name in registry}
    for name, handler in fakes.items():
        if name in registry: registry[name]["handlers"] = [events._queries._ctx_decorator(handler)]
        else: events.query(name)(handler)
    yield state
    for name in fakes:
        if name in saved: registry[name]["handlers"] = saved[name]
        else: registry.pop(name, None)


async def shop(price: float = 100.0):
    from webfluid.core.ext import db
    from webfluid.extensions.security.models import User
    from additives.ocean.models.additive import Additive, AdditiveRelease
    from additives.ocean.models.maintainer import Publisher
    suffix = uuid4().hex[:10]
    async with db.async_executor(model=User) as e:
        buyer = await e.insert(User(f"buyer{suffix}", f"b{suffix}@example.invalid"), True)
        seller = await e.insert(User(f"seller{suffix}", f"s{suffix}@example.invalid"), True)
        publisher = Publisher(seller.id, f"Maintainer {suffix}")
        publisher.lifetime_license = True
        publisher = await e.insert(publisher, True)
        package = Additive(f"cp-{suffix}", "All-Rights-Reserved")
        package.pid, package.price = publisher.id, price
        await e.insert(package, True)
        release = AdditiveRelease(package.id, "1.0.0")
        await e.insert(release, True)
        return SimpleNamespace(buyer=SimpleNamespace(id=buyer.id, email=buyer.email, username=buyer.username),
                               seller=seller.id, publisher=publisher.id, package=package.id)


async def bundle_of(s, count: int = 2):
    from webfluid.core.ext import db
    from additives.ocean.models.additive import Additive, AdditiveRelease
    from additives.ocean.models.bundles import Bundle, BundleItem
    async with db.async_executor(model=Bundle) as e:
        ids = [s.package]
        for index in range(1, count):
            extra = Additive(f"{s.package}-{index}", "All-Rights-Reserved")
            extra.pid, extra.price = s.publisher, 30.0
            await e.insert(extra, True)
            await e.insert(AdditiveRelease(extra.id, "1.0.0"), True)
            ids.append(extra.id)
        bundle = await e.insert(Bundle(f"Bundle {s.package}", 150.0, pid=s.publisher), True)
        for package_id in ids: await e.insert(BundleItem(bundle.id, "additive", package_id), True)
        return str(bundle.id), ids


async def offer(s, audience: str = "B2C", target_type: str = "additive", target_id=None):
    from additives.ocean.api.v1 import purchases
    return await purchases.offer_request(target_type, target_id or s.package, s.buyer, audience)


async def buy(s, view: dict, audience: str = "B2C", target_type: str = "additive", target_id=None,
              accepted=None):
    from additives.ocean.api.v1 import purchases
    from additives.ocean.schemas.v1 import PurchaseCreate
    statements = [item["id"] for item in view["statements"]] if accepted is None else accepted
    return await purchases.create_request(PurchaseCreate(
        target_type=target_type, target_id=target_id or s.package, audience=audience, offer=view["offer"],
        digest=view["digest"], accepted=statements), s.buyer)


async def agreement(token: str, withdrawal: bool = False) -> dict:
    from webfluid.core.ext import events
    return await events.request("compliance_agreement:get", {"additive": "ocean", "agreement": token,
                                                             "withdrawal": withdrawal})


async def settle(world, created: dict) -> dict:
    from additives.ocean.events.payments import mark_paid
    from additives.ocean.services import OfferService
    from additives.stripe.models.stripe import Payment
    from webfluid.core.ext import db
    async with db.async_executor(model=Payment) as e:
        payment = (await e.exec(select(Payment).where(Payment.id == created["payment_id"]))).first()
        payment.status = "paid"
        world.charge = {"id": f"ch_{payment.id}", "amount": int(round(payment.amount * 119)) if
                        world.behavior == "exclusive" else int(round(payment.amount * 100)), "amount_refunded": 0}
    await mark_paid(created["payment_id"])
    return await OfferService.conclude(created["id"]) or {}


async def until(check, timeout: float = 15.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        result = await check()
        if result: return result
        await asyncio.sleep(0.05)
    return await check()


async def fluid_archive(token: str) -> dict:
    from webfluid.core.ext import events
    return await events.request("compliance_archive:status", {"additive": "ocean", "reference": f"agreement:{token}"})


async def fluid_withdrawals(token: str) -> list:
    from webfluid.core.ext import events
    return await events.request("compliance_withdrawal:list", {"additive": "ocean", "agreement": token})
