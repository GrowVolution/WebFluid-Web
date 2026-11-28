from fastapi import HTTPException
from sqlalchemy import select
import json, pytest
from test_descriptions import ask, maker, package, registry, row, suffix


@pytest.fixture
def quiet(monkeypatch):
    from additives.ocean.events import contracts
    monkeypatch.setattr(contracts, "_later", lambda *args: None)


async def test_readonly_disclosure_fields_cannot_be_forged_and_deleting_releases_the_description(fluid, registry):
    from additives.ocean.services import DescriptionService
    owner = await maker()
    ident = await package(owner, texts={"en": "Text"})
    target = await row(ident)
    draft = await DescriptionService.refresh(target, owner.uid)
    from additives.compliance.services.descriptions import DescriptionService as Store
    forged = await Store.save("ocean", "package", f"additive/{ident}", draft["locales"],
                              {"dependency_state": "complete", "paid_dependencies": True}, owner.uid, trusted=False)
    assert forged["fields"]["dependency_state"] == "none" and forged["fields"]["paid_dependencies"] is False
    await DescriptionService.link_release("additives", target, "1.0.0", owner.uid)
    removed = await DescriptionService.remove("additive", ident)
    assert removed["removed"] is True
    assert [item["holders"] for item in removed["retained"]] == [
        [DescriptionService.holder("release", "additives", ident, "1.0.0")]]
    assert await DescriptionService.reference(target) is None


async def review_case(registry, requires: dict = None):
    from webfluid.core.ext import db
    from additives.ocean.models.additive import Additive, AdditiveRelease
    from additives.ocean.services import ReleaseService, ReviewService
    owner = await maker()
    ident = f"review-{suffix()}"
    import additives.ocean as ocean
    from pathlib import Path
    manifest = json.loads((Path(ocean.__file__).parent / "manifest.json").read_text(encoding="utf-8"))
    manifest.update(id=ident, version="1.0.0", requires=requires or {})
    async with db.async_executor(model=Additive) as e:
        target = Additive(ident, "All-Rights-Reserved")
        target.pid, target.price, target.locales = owner.publisher, 25.0, "en"
        await e.insert(target, True)
        await e.insert(AdditiveRelease(ident, "1.0.0", requires or None), True)
        ReleaseService.store("additives", ident, "1.0.0", ReleaseService._pack([
            ("manifest.json", json.dumps(manifest).encode())]))
        review = await ReviewService.open(e, target, "1.0.0", owner.uid)
    return owner, ident, review.id, manifest


async def described(review_id: int, uid: int) -> dict:
    from webfluid.core.ext import db
    from additives.ocean.models.cases import PackageReview
    from additives.ocean.services import ReviewService
    async with db.async_executor(model=PackageReview) as e:
        return await ReviewService.describe(e, await ReviewService.get(e, review_id), uid)


async def test_reviews_name_each_change_and_identify_the_approved_revision(fluid, registry, quiet):
    from additives.ocean.services import DescriptionService, PlatformService, ReleaseService, ReviewService
    from additives.compliance.services.descriptions import DescriptionService as Store
    from PIL import Image
    from io import BytesIO
    admin = await PlatformService.admin_uid()
    owner, ident, review_id, manifest = await review_case(registry)
    await ReviewService.decide(admin, review_id, "request_changes", "Bitte Text", 1)

    target = await row(ident)
    draft = await DescriptionService.refresh(target, owner.uid)
    await ask("compliance_description:save", {**DescriptionService.of(target), "fields": draft["fields"],
                                              "locales": {"en": "Neuer Text"}})
    view = await described(review_id, admin)
    changes = {item["part"]: item["changed"] for item in view["changes"]}
    assert changes == {"text": True, "images": False, "dependencies": False, "sources": False, "artifact": False}
    assert view["revision"] == 2 and view["description"]["draft"] is True

    image = BytesIO()
    Image.new("RGB", (20, 10), (10, 20, 30)).save(image, "PNG")
    medium = await Store.upload("ocean", "package", f"additive/{ident}", owner.uid, image.getvalue())
    draft = await DescriptionService.view(target, draft=True)
    await ask("compliance_description:save", {**DescriptionService.of(target), "fields": draft["fields"],
                                              "locales": {"en": draft["locales"]["en"]
                                                          + f'<p><img src="{medium["url"]}" alt="Bild"></p>'}})
    view = await described(review_id, admin)
    changes = {item["part"]: item["changed"] for item in view["changes"]}
    assert changes["images"] is True and view["revision"] == 3

    registry.answers.update({"needed-lib": 200})
    manifest["requires"] = {"packages": ["needed-lib>=1"]}
    await ReviewService.replace_artifact(owner.uid, "additives", target, ReleaseService._pack([
        ("manifest.json", json.dumps(manifest).encode())]))
    from webfluid.core.ext import db
    assert (await row(ident)).releases[0].requirements == {"packages": ["needed-lib>=1"]}
    view = await described(review_id, admin)
    changes = {item["part"]: item["changed"] for item in view["changes"]}
    assert changes["artifact"] is True and changes["dependencies"] is True
    assert view["disclosure"]["required"][0]["name"] == "needed-lib"

    from additives.ocean.models.additive import Additive
    registry.answers.update({"needed-lib": 404})
    from additives.ocean.services import RegistryService
    RegistryService._cache.clear()
    async with db.async_executor(model=Additive) as e:
        fresh = (await e.exec(select(Additive).where(Additive.id == ident))).first()
        from additives.ocean.services import DependencyService
        await DependencyService.compute(e, fresh)
        await DependencyService.map(e, fresh, "python", "needed-lib", owner.uid, url="https://example.org/lib")
        await DependencyService.compute(e, fresh)
    view = await described(review_id, admin)
    changes = {item["part"]: item["changed"] for item in view["changes"]}
    assert changes["sources"] is True
    revision = view["revision"]

    with pytest.raises(HTTPException) as caught:
        await ReviewService.decide(admin, review_id, "approve", None, revision - 1)
    assert caught.value.detail == "REVIEW_OUTDATED"
    approved = await ReviewService.decide(admin, review_id, "approve", None, revision)
    assert approved["status"] == "approved" and approved["approved_revision"] == 1
    assert approved["approved_digest"] and approved["approved_disclosure_digest"]
    reference = await DescriptionService.reference(await row(ident))
    assert reference["digest"] == approved["approved_digest"]
    pins = await DescriptionService.pin(await row(ident), 1, DescriptionService.holder("review", review_id))
    assert DescriptionService.holder("review", review_id) in pins["holders"]
    assert DescriptionService.holder("release", "additives", ident, "1.0.0") in pins["holders"]
    release = (await row(ident)).releases[0]
    assert release.description_revision == 1 and release.description_digest == approved["approved_digest"]
    final = await described(review_id, admin)
    assert final["description"]["revision"] == 1 and final["description"]["draft"] is False
