from fastapi import HTTPException
from importlib import import_module
from datetime import datetime, timedelta, UTC
from uuid import uuid4
import hashlib, json, pytest_asyncio


PASSWORD = "Sup3r-Secret!pass"
IMPORT = "compliance_agreement:import"
STUB = {"calls": [], "records": {}}


def _module(name: str):
    return import_module(f"additives.stripe-connect.{name}")


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None, microsecond=0)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def _stub(data):
    key = (data.get("additive"), data.get("reference"))
    content = json.dumps(data, sort_keys=True, default=str)
    known = STUB["records"].get(key)
    if known is not None:
        if known[1] != content: raise HTTPException(status_code=409, detail="AGREEMENT_IMPORT_CONFLICT")
        return {"version": 1, "agreement": known[0], "repeated": True, "view": {"agreement": known[0]}}
    token = f"legacy_{uuid4().hex[:12]}"
    STUB["records"][key] = (token, content)
    return {"version": 1, "agreement": token, "repeated": False,
            "view": {"agreement": token, "status": data.get("status"), "legacy": True}}


class Bus:
    def __init__(self, real, failing: set):
        self.real, self.failing, self.calls = real, failing, []

    def __getattr__(self, name):
        return getattr(self.real, name)

    async def request(self, name, data=None):
        reference = data.get("reference") if isinstance(data, dict) else None
        self.calls.append((name, reference, data))
        if reference in self.failing: raise HTTPException(status_code=503, detail="UNAVAILABLE")
        return await self.real.request(name, data)


async def _user(name: str) -> int:
    from webfluid.core.ext import db
    from webfluid.extensions.security.models import User
    async with db.async_executor(model=User) as e:
        return (await e.insert(User(f"{name}-{uuid4().hex[:8]}", f"{name}-{uuid4().hex[:8]}@example.invalid"),
                               True)).id


async def _emails(uids: set[int]) -> set[str]:
    from webfluid.core.ext import db
    from webfluid.extensions.security.models import User
    from sqlalchemy import select
    async with db.async_executor(model=User) as e:
        return set((await e.exec(select(User.email).where(User.id.in_(uids)))).all())


async def _announced_to_legacy_merchants(uid: int, monkeypatch):
    from webfluid.core.ext import db
    from sqlalchemy import delete, select
    from decimal import Decimal
    services, model = _module("services"), _module("models.partner").PartnerTerms
    partner = services.PartnerService
    async with db.async_executor(model=model) as e:
        await e.exec(delete(model), scalars=False)
    original = partner.attachments

    async def captured(language):
        return [*await original(language), {"id": "platform-terms", "name": "platform-terms", "version": 1,
                                            "text": "# Nutzungsbedingungen\n\nFassung 1.\n"}]

    async with partner.background():
        assert [item["reason"] for item in await partner.check()] == ["TERMS_RECORDED"]
        assert (await partner.view(uid))["relationship"]["state"] == "accepted"
        monkeypatch.setattr(partner, "attachments", captured)
        assert [item["reason"] for item in await partner.check()] == ["TERMS_RECORDED"]
        assert (await partner.view(uid))["relationship"]["state"] == "accepted"
        assert [item["reason"] for item in await partner.check()] == ["TERMS_CURRENT"]
        monkeypatch.setattr(services.FeeService, "default_rate", Decimal("0.15"))
        assert [item["reason"] for item in await partner.check()] == ["TERMS_ANNOUNCED"]
        view = await partner.view(uid)
        assert [item["reason"] for item in await partner.check()] == ["TERMS_CURRENT"]
    async with db.async_executor(model=model) as e:
        outcome = json.loads((await e.exec(select(model))).first().outcome)
        await e.exec(delete(model), scalars=False)
    assert uid in outcome["legacy"] and outcome["queued"] >= 1
    assert view["relationship"]["state"] == "change_pending" and view["enrollable"]
    assert view["relationship"]["notice"]["kind"] == "terms_change"


async def register(make, name: str):
    client = make()
    response = await client.post("/auth/api/v1/users/create", json={
        "username": name, "email": f"{name}@example.com", "password": PASSWORD},
        headers={"X-CSRF-Token": client.cookies.get("csrf_token") or ""})
    assert response.status_code == 200, response.text
    return client


@pytest_asyncio.fixture
async def legacy(fluid, tmp_path, monkeypatch):
    from webfluid.core.ext import db, events, mail
    connect, terms = _module("models.connect"), _module("models.terms")
    service = _module("services").LegacyService
    if not events.has_query(IMPORT):
        events.query(IMPORT)(_stub)
        STUB["installed"] = True
    monkeypatch.setattr(service, "root", tmp_path)
    sent = []

    async def send(*args, **kwargs): sent.append((args, kwargs))

    monkeypatch.setattr(mail, "asend", send)
    texts = {("connect", 1, "de"): "# Händlerbedingungen\n\nFassung 1.\n",
             ("connect", 1, "en"): "# Merchant terms\n\nRevision 1.\n",
             ("connect", 2, "de"): "# Händlerbedingungen\n\nFassung 2.\n",
             ("platform", 1, "de"): "# Nutzungsbedingungen\n\nFassung 1.\n"}
    entries = {}
    for (document, number, locale), text in texts.items():
        path = f"{document}/{locale}/{number:04d}-{_digest(text)[:16]}.md"
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        stored = text if (document, number) != ("connect", 2) else text.replace("2.", "2, geändert.")
        (tmp_path / path).write_bytes(stored.encode("utf-8"))
        entries.setdefault((document, number), {})[locale] = {"hash": _digest(text), "path": path}
    moment = _now() - timedelta(days=60)
    first, second = await _user("legacy-a"), await _user("legacy-b")
    async with db.async_executor(model=terms.TermsRevision) as e:
        revisions = {}
        for (document, number), locales in entries.items():
            row = terms.TermsRevision(document, number, _digest(json.dumps(locales, sort_keys=True)), locales,
                                      "templates/terms.html", number > 1)
            row.captured_at = moment + timedelta(days=number)
            revisions[(document, number)] = await e.insert(row, True)
        rows = {"hash": connect.MerchantAcceptance(first, "abcdef0123456789", "/terms", "de"),
                "tracked": connect.MerchantAcceptance(first, "r1:aaaaaaaaaaaa", None, "de", "connect", 1),
                "platform": connect.MerchantAcceptance(first, "r1:bbbbbbbbbbbb", "/terms", "de", "platform", 1)}
        rows["hash"].accepted_at = moment
        rows["tracked"].accepted_at = moment + timedelta(days=2)
        rows["platform"].accepted_at = moment + timedelta(days=2, seconds=1)
        for key in rows: rows[key] = await e.insert(rows[key], True)
        covered = connect.MerchantConsent(first)
        covered.accepted_at = moment
        await e.insert(covered, True)
        early = connect.MerchantConsent(second)
        early.accepted_at = moment - timedelta(days=30)
        await e.insert(early, True)
        notice = terms.TermsNotice(f"terms:connect:2:merchant:{first}", first, "merchant",
                                   revisions[("connect", 2)].id, "connect", "de")
        notice.sent_at, notice.effective_at = moment + timedelta(days=3), moment + timedelta(days=19)
        notice.attempts = 1
        await e.insert(notice, True)
        unsent = terms.TermsNotice(f"terms:platform:1:user:{second}", second, "user", revisions[("platform", 1)].id,
                                   "platform", None)
        await e.insert(unsent, True)
        pending = terms.TermsNotice(f"terms:platform:1:merchant:{first}", first, "merchant",
                                    revisions[("platform", 1)].id, "platform", "de")
        await e.insert(pending, True)
    return {"first": first, "second": second, "texts": texts, "sent": sent, "rows": rows, "moment": moment}


async def test_legacy_terms_import_is_idempotent_across_restarts_and_sends_nothing(legacy, client_factory,
                                                                                  monkeypatch):
    from webfluid.core.ext import events
    module = _module("services.legacy")
    service, partner = module.LegacyService, _module("services").PartnerService
    first, second, rows = legacy["first"], legacy["second"], legacy["rows"]
    consent = f"consent:{second}"

    bus = Bus(events, {consent})
    monkeypatch.setattr(module, "events", bus)
    async with partner.background():
        outcome = await service.run()
    assert outcome["failed"] == 1
    ledger = await service._ledger()
    assert ledger[f"agreement:{consent}"].state == "failed"
    assert ledger["agreement:consent:" + str(first)].reason == "COVERED_BY_ACCEPTANCE"
    assert (ledger["terms:connect:2:de"].state, ledger["terms:connect:2:de"].reason) == ("gap",
                                                                                         "TERMS_ARCHIVE_ALTERED")
    for reference in ("terms:connect:1:de", "terms:connect:1:en", "terms:platform:1:de"):
        assert ledger[reference].state == "imported", reference

    calls = {reference: data for name, reference, data in bus.calls if name == IMPORT}
    tracked = calls[f"acceptance:{rows['tracked'].id}"]
    assert (tracked["status"], tracked["role"], tracked["kind"], tracked["path"], tracked["language"]) == \
        ("effective", "merchant", "PLATFORM_PARTNER", "ongoing", "de")
    assert tracked["document"] == {"archive": ledger["terms:connect:1:de"].target}
    assert [item["id"] for item in tracked["accepted"]] == ["terms", "platform-terms-1"]
    assert tracked["gaps"] == ["STATEMENTS_NOT_RECORDED"] and tracked["legacy_note"]
    hashed = calls[f"acceptance:{rows['hash'].id}"]
    assert hashed["status"] == "ended" and "document" not in hashed
    assert "CONTRACT_DOCUMENT_MISSING" in hashed["gaps"] and hashed["facts"]["version"] == "abcdef0123456789"

    bus.failing.clear()
    bus.calls.clear()
    async with partner.background():
        await service.run()
    imports = [reference for name, reference, _ in bus.calls if name == IMPORT]
    assert imports == [consent]
    early = next(data for name, reference, data in bus.calls if name == IMPORT and reference == consent)
    assert early["status"] == "effective" and "document" not in early
    assert early["gaps"] == ["TERMS_VERSION_UNKNOWN", "CONTRACT_DOCUMENT_MISSING", "STATEMENTS_NOT_RECORDED"]
    assert [item["id"] for item in early["accepted"]] == ["terms"]

    bus.calls.clear()
    async with partner.background():
        again = await service.run()
    assert again == {"imported": 0, "failed": 0, "pending": 0, "skipped": 0}
    assert not [call for call in bus.calls if call[0] in (IMPORT, service.ARCHIVE, service.NOTICE)]
    assert legacy["sent"] == []

    async with partner.background():
        sent = await events.request("compliance_notice:get",
                                    {"reference": f"stripe-connect:legacy:terms:connect:2:merchant:{first}"})
        unsent = await events.request("compliance_notice:get",
                                      {"reference": f"stripe-connect:legacy:terms:platform:1:user:{second}"})
    assert (sent["state"], sent["legacy"], sent["attempts"]) == ("sent", True, 0)
    assert sent["effective_at"].startswith((legacy["moment"] + timedelta(days=19)).date().isoformat())
    assert unsent is None or unsent["state"] == "cancelled"
    ledger = await service._ledger()
    assert ledger[f"notice:terms:platform:1:user:{second}"].state == "imported"
    assert ledger[f"notice:terms:platform:1:merchant:{first}"].state == "imported"
    assert not [reference for reference in ledger if reference.startswith("announce:")]

    recipients = await _emails({first, second})
    async with partner.background():
        await import_module("additives.compliance.services").NoticeService.deliver()
    targets = [kwargs.get("to") for _, kwargs in legacy["sent"]]
    assert not [to for to in targets if set(to if isinstance(to, (list, tuple)) else [to]) & recipients]

    if not STUB.get("installed"):
        async with partner.background():
            merchant = await partner.view(first)
            view = await partner.view(second)
        assert (merchant["relationship"]["state"], merchant["relationship"]["notice"]) == ("accepted", None)
        assert merchant["relationship"]["legacy"] and merchant["enrollable"]
        assert view["relationship"]["state"] == "accepted" and view["enrollable"]

    if not STUB.get("installed"):
        await _announced_to_legacy_merchants(second, monkeypatch)

    client = await register(client_factory, "legacyreader")
    for locale, key in (("de", ("connect", 1, "de")), ("en", ("connect", 1, "en"))):
        response = await client.get(f"/connect/api/v1/terms/connect/1?locale={locale}")
        assert response.status_code == 200, response.text
        assert response.json()["markdown"] == legacy["texts"][key] and response.json()["locale"] == locale
    platform = await client.get("/connect/api/v1/terms/platform/1?locale=en")
    assert platform.status_code == 200 and platform.json()["locale"] == "de"
    altered = await client.get("/connect/api/v1/terms/connect/2?locale=de")
    assert (altered.status_code, altered.json()["detail"]) == (409, "TERMS_ARCHIVE_ALTERED")
    assert (await client.get("/connect/api/v1/terms/connect/9")).status_code == 404
