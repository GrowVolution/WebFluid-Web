from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from sqlalchemy import select
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import base64, hashlib, io, json, os, pytest, shutil, subprocess, tarfile, tempfile
from purchase_world_integration import buy, offer, settle, shop, world
from purchase_world import purchase_of, requesting as purchasing
from test_archive_handover import ask, listed, mails, now, people, requesting


HARNESS = Path(__file__).resolve().parents[3] / "additives" / "ocean" / "tests" / "archive_open.mjs"


def b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def envelope(prefix: str, key: bytes, text: str) -> str:
    nonce = os.urandom(12)
    return prefix + b64e(nonce + AESGCM(key).encrypt(nonce, text.encode("utf-8"), None))


def opened(key: bytes, value: str) -> str:
    raw = b64d(value[3:])
    return AESGCM(key).decrypt(raw[:12], raw[12:], None).decode("utf-8")


def _node():
    return os.environ.get("NODE") or shutil.which("node")


async def test_legacy_sets_keep_their_recorded_scheme_and_open_where_they_were_sealed(fluid, mails):
    from webfluid.core.ext import db
    from additives.ocean.models.archives import Archive, ArchiveSet
    from additives.ocean.services import ComplianceService
    from additives.ocean.utils import encrypt
    s = await people()
    account_key, set_key = os.urandom(32), os.urandom(32)
    concluded = datetime(now().year - 2, 5, 4, 12)
    sealed_record = {"purchase": {"id": 9001, "status": "paid"}, "customer": "UID[009001]",
                     "contract": {"number": "OC-2024-009001", "document": "# Sealed contract\n",
                                  "licensor": {"name": "Shop GmbH", "country": "DE"}}}
    server_record = {"purchase": {"id": 9002, "status": "refunded"}, "customer": "UID[009002]",
                     "contract": {"number": "OC-2024-009002", "document": "# Server contract\n",
                                  "licensor": {"name": "Shop GmbH", "country": "DE"}}}
    sealed_payload = envelope("a1.", set_key, json.dumps(sealed_record, ensure_ascii=False))
    wrapped = envelope("e1.", account_key, b64e(set_key))
    async with db.async_executor(model=ArchiveSet) as e:
        client = ArchiveSet(9001, "seller", s.seller)
        client.scheme, client.wrapped_key, client.sealed_at = "account", wrapped, concluded + timedelta(days=400)
        client = await e.insert(client, True)
        server = await e.insert(ArchiveSet(9002, "seller", s.seller), True)
        first = Archive(client.id, "OC-2024-009001", concluded, "B2C", "license", "paid", "additive", s.package, 8,
                        sealed_payload)
        second = Archive(server.id, "OC-2024-009002", concluded, "B2C", "license", "refunded", "additive", s.package,
                         8, encrypt(json.dumps(server_record, ensure_ascii=False)))
        second.retention_override, second.country, first.country = 12, "de", "de"
        first, second = await e.insert(first, True), await e.insert(second, True)
        references = (f"legacy:archive:{first.id}", f"legacy:archive:{second.id}")

    summary = await ComplianceService.import_legacy(("archive",))
    assert summary["archive"]["failed"] == 0 and summary["archive"]["done"] >= 2

    client_view = await ask("compliance_archive:status", {"additive": "ocean", "reference": references[0]})
    server_view = await ask("compliance_archive:status", {"additive": "ocean", "reference": references[1]})
    assert (client_view["method"], client_view["scheme"], client_view["protection"]) == ("client", "ocean-a1",
                                                                                         "recipient")
    assert (server_view["method"], server_view["scheme"]) == ("consumer", "ocean-fernet")
    assert client_view["legacy"] and server_view["legacy"]
    assert client_view["holder"] == {"kind": "account", "uid": s.seller}
    until = datetime(concluded.year + 12, 12, 31, 23, 59, 59).isoformat()
    assert server_view["retention"]["manual_mode"] == "replace"
    assert server_view["retention"]["manual_until"].startswith(until)

    async with requesting(fluid):
        client_read = await ask("compliance_archive:read", {"additive": "ocean", "reference": references[0],
                                                           "uid": s.seller})
        server_read = await ask("compliance_archive:read", {"additive": "ocean", "reference": references[1],
                                                           "uid": s.seller})
        with pytest.raises(HTTPException) as stranger:
            await ask("compliance_archive:read", {"additive": "ocean", "reference": references[1], "uid": s.buyer})
    assert stranger.value.status_code == 403
    sealed = client_read["sealed"]
    assert client_read["content"] is None and sealed["legacy"] is True and sealed["method"] == "client"
    assert sealed["payload"] == sealed_payload and sealed["wrapped"] == wrapped and sealed["key_scheme"] == "users-e1"
    assert json.loads(opened(b64d(opened(account_key, sealed["wrapped"])), sealed["payload"])) == sealed_record
    assert server_read["content"] == server_record

    entries = {entry["reference"]: entry for entry in await listed(s.seller)}
    assert entries[references[0]]["protection"] == "recipient" and entries[references[0]]["sealed"] is True
    assert entries[references[1]]["document"] is True and entries[references[1]]["retention"]["manual"] == 12
    assert await listed(s.buyer) == []
    assert mails == []

    node = _node()
    if not node: pytest.skip("Set NODE to a Node.js 24+ binary to open the legacy set with compliance.js.")
    script = Path(os.getcwd()) / "additives" / "compliance" / "static" / "js" / "compliance.js"
    with tempfile.TemporaryDirectory() as folder:
        scenario = Path(folder) / "scenario.json"
        scenario.write_text(json.dumps({"sealed": sealed, "account_key": b64e(account_key)}), encoding="utf-8")
        result = subprocess.run([node, str(HARNESS), str(script), str(scenario)], capture_output=True, check=True,
                                cwd=HARNESS.parent)
    answer = json.loads(result.stdout)
    assert answer["error"] is None and answer["result"] == sealed_record


async def test_a_download_renders_the_eula_template_agreed_in_the_offer(fluid, world, mails, monkeypatch):
    from webfluid.core.ext import db
    from additives.ocean.api.v1.download import _assemble
    from additives.ocean.models.additive import Additive
    from additives.ocean.services import ComplianceService, LicenseService, ReleaseService
    s = await shop()
    agreed, later = "# Agreed terms for {{ software_name }} {{ version }}\n", "# Later terms\n"
    LicenseService.write_document("EULA", "additives", s.package, agreed)
    monkeypatch.setattr(ReleaseService, "read_release", lambda *_: ReleaseService._pack([("demo.py", b"pass")]))
    try:
        async with purchasing(fluid):
            view = (await offer(s))["offers"]["B2C"]
            created = await buy(s, view)
            await settle(world, created)
            entry = (await purchase_of(created["id"])).references["eulas"][0]
            assert entry["template"] == hashlib.sha256(agreed.encode()).hexdigest() != entry["hash"]
            assert ComplianceService.agreed_license(entry) == agreed
            LicenseService.write_document("EULA", "additives", s.package, later)
            async with db.async_executor(model=Additive) as e:
                package = (await e.exec(select(Additive).where(Additive.id == s.package))).first()
            archive, injected, _ = await _assemble("additives", package, package.releases[0],
                                                   SimpleNamespace(id=s.buyer.id))
    finally:
        LicenseService.delete_document("EULA", "additives", s.package)
    assert injected == ["EULA.md", "license.json"]
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        assert tar.extractfile("EULA.md").read().decode() == f"# Agreed terms for {s.package} 1.0.0\n"
