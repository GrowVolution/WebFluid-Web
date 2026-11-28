from fastapi import HTTPException
import pytest
from purchase_world_integration import agreement, buy, mails, offer, settle, shop as seed, until, world
from purchase_world import purchase_of, requesting


async def test_the_buyers_country_selects_law_contract_and_statements(fluid, world, mails):
    from additives.ocean.services import ContractService
    async with requesting(fluid):
        s = await seed()
        found = {}
        from additives.stripe.services import TaxEstimateService
        for country, region in (("DE", None), ("AT", None), ("CH", None), ("US", "CA"), ("JP", None)):
            world.billing, world.region = country, region
            TaxEstimateService.billing_address.return_value = {
                "country": "US", "state": "CA", "postal_code": "94105"} if country == "US" else None
            answer = await offer(s)
            assert answer["available"] and answer["audiences"] == ["B2C"], (country, answer["reasons"])
            found[country] = answer["offers"]["B2C"]
        assert {code: view["jurisdiction"] for code, view in found.items()} == {
            "DE": "DE", "AT": "AT", "CH": "CH", "US": "US-CA", "JP": "JP"}
        statements = {code: [item["id"] for item in view["statements"]] for code, view in found.items()}
        assert statements["DE"] == statements["AT"] == ["terms", "consent", "acknowledge"]
        assert statements["CH"] == ["terms"] and statements["JP"] == ["terms"]
        assert statements["US"] == ["terms", "license"]
        german, austrian = found["DE"]["document"]["markdown"], found["AT"]["document"]["markdown"]
        swiss, californian = found["CH"]["document"]["markdown"], found["US"]["document"]["markdown"]
        japanese = found["JP"]["document"]["markdown"]
        assert "§§ 327 ff. BGB" in german and "Widerrufsbelehrung" in german
        assert "Verbrauchergewährleistungsgesetz" in austrian and "BGB" not in austrian and "FAGG" in austrian
        assert "Kein Widerrufsrecht" in swiss and "BGB" not in swiss
        assert "ausschliesslich" in swiss and "ausschließlich" not in swiss
        assert "Software und Lizenzen" in swiss and "Updatezeitraums schuldet der Anbieter" in swiss
        assert "License, not a sale" in californian and "Software and licenses" in californian
        assert "License terms (EULA)" in californian and "No right to cancel" in californian
        assert "ソフトウェア及びライセンス" in japanese and "特定商取引法に基づく表示" in japanese
        assert found["JP"]["language"]["shown"] == "ja" and found["US"]["language"]["shown"] == "en"
        assert found["CH"]["withdrawal"]["right"] == "none" and found["AT"]["withdrawal"]["right"] == "statutory"
        await ContractService.refresh(True)
        assert ContractService.supported == frozenset({"DE", "AT", "CH", "US-CA", "JP"})
        assert ContractService.available(None, "at") is True and ContractService.available(None, "us-ca") is True
        assert ContractService.available(None, "us") is None and ContractService.available(None, "us-ny") is False
        assert ContractService.available(None, "de-by") is True
        assert ContractService.country_name("us-ca", "en") == "United States (CA)"


async def test_missing_or_unsupported_regions_say_what_the_buyer_can_do(fluid, world, mails):
    async with requesting(fluid):
        s = await seed()
        world.billing, world.region = "US", None
        answer = await offer(s)
        assert not answer["available"] and answer["reasons"]["B2C"] == ["REGION_REQUIRED"]
        assert answer["outcomes"]["B2C"]["status"] == "details_required"
        assert answer["outcomes"]["B2C"]["action"] == "collect"
        assert answer["notice"]["action"] == "collect" and answer["notice"]["reason"] == "REGION_REQUIRED"
        assert answer["notice"]["text"] and answer["notice"]["text"] != "REGION_REQUIRED" and answer["notice"]["title"]
        world.region = "NY"
        answer = await offer(s)
        assert answer["reasons"]["B2C"] == ["REGION_UNSUPPORTED"] and answer["country"] == "US-NY"
        assert answer["outcomes"]["B2C"]["action"] == "block" and answer["notice"]["action"] == "block"


async def test_business_purchases_keep_the_operators_law(fluid, world, mails):
    async with requesting(fluid):
        s = await seed()
        world.billing = "CH"
        answer = await offer(s, "B2B")
        view = answer["offers"]["B2B"]
        assert view["jurisdiction"] == "DE" and view["law"]["rule"] == "choice"
        assert [item["id"] for item in view["statements"]] == ["terms", "business"]
        assert "§ 14 BGB" in view["document"]["markdown"]


async def test_austrian_and_swiss_purchases_are_confirmed_concluded_and_kept(fluid, world, mails):
    async with requesting(fluid):
        for country, right, phrase in (("AT", "statutory", "österreichisches Recht"),
                                       ("CH", "none", "schweizerisches Recht")):
            s = await seed()
            world.billing = world.paid_in = country
            view = (await offer(s))["offers"]["B2C"]
            created = await buy(s, view)
            concluded = await settle(world, created)
            assert concluded.get("status") == "concluded" and concluded["number"]
            stored = await purchase_of(created["id"])
            assert stored.status == "paid" and stored.country == country.lower()
            kept = await agreement(created["agreement"], True)
            assert kept["status"] == "concluded" and kept["withdrawal"]["right"] == right
            assert kept["language"]["authoritative"] == "de" and kept["archive_id"]
            assert stored.references["compliance"]["policy"].startswith("2026-")
            from webfluid.core.ext import events
            content = await events.request("compliance_archive:read", {
                "additive": "ocean", "reference": f"agreement:{created['agreement']}", "uid": s.buyer.id})
            document = (content.get("content") or {}).get("document") or ""
            assert phrase in document and concluded["number"] in document

        async def confirmed():
            return len([mail for mail in mails if mail.get("attachments")]) >= 2

        assert await until(confirmed)


async def test_a_refused_statement_keeps_the_order_unplaced(fluid, world, mails):
    async with requesting(fluid):
        s = await seed()
        from additives.stripe.services import TaxEstimateService
        world.billing, world.region = "US", "CA"
        located = await offer(s)
        assert located["reasons"]["B2C"] == ["TAX_LOCATION_INCOMPLETE", "TAX_INCOMPLETE"]
        assert located["outcomes"]["B2C"]["status"] == "details_required"
        TaxEstimateService.billing_address.return_value = {"country": "US", "state": "CA", "postal_code": "94105"}
        view = (await offer(s))["offers"]["B2C"]
        with pytest.raises(HTTPException) as refused:
            await buy(s, view, accepted=["terms"])
        detail = refused.value.detail
        assert (detail.get("code") if isinstance(detail, dict) else detail) == "STATEMENTS_REQUIRED"
        assert world.created == []
