from fastapi import HTTPException
from sqlalchemy import select, update
from datetime import timedelta
import asyncio, pytest
from test_consumer_protection import now, seed
from test_governance import admin_uid, quiet
from test_termination_declarations import outbox, publisher


async def seller_email(uid: int) -> str:
    from webfluid.core.ext import db
    from webfluid.extensions.security.models import User
    async with db.async_executor(model=User) as e:
        return (await e.exec(select(User.email).where(User.id == uid))).first()


async def deliver_compliance():
    from additives.compliance.services import NoticeService
    await NoticeService.deliver()


async def until(check, attempts: int = 50):
    for _ in range(attempts):
        if await check(): return True
        await asyncio.sleep(0.05)
    return False


async def test_a_delivered_termination_mail_starts_the_period_and_blocks_at_the_end(fluid, quiet, outbox):
    from webfluid.core.ext import db
    from additives.compliance.models import Declaration
    from additives.ocean.models.maintainer import SCHEDULED
    from additives.ocean.services import ModerationService, TerminationService
    admin = await admin_uid()
    s = await seed()
    announced = await ModerationService.announce_termination(admin, "publisher", s.publisher, "Vertragsverstoß",
                                                             "Wiederholt falsche Lizenzangaben.")
    reference = announced["termination_reference"]
    assert announced["termination_notice_at"] and announced["termination_effective_at"] is None
    declaration = await TerminationService.get(reference)
    assert declaration["recipients"] == [s.seller] and declaration["status"] == "pending"
    assert declaration["facts"] == "Wiederholt falsche Lizenzangaben." and declaration["decided_by"] == f"admin:{admin}"
    assert [item["key"] for item in outbox["pushes"]] == ["OCEAN_PUSH_TERMINATION_ANNOUNCED"]
    assert outbox["pushes"][0]["uid"] == s.seller and outbox["pushes"][0]["thread"] == "termination"
    assert s.seller in outbox["changed"]
    assert await TerminationService.badge(s.seller) == ("ocean", 1)
    again = await ModerationService.announce_termination(admin, "publisher", s.publisher, "Vertragsverstoß")
    assert again["termination_reference"] == reference and len(outbox["pushes"]) == 1
    assert (await TerminationService.get(reference))["revision"] == 1
    assert await ModerationService.terminations() == 0

    await deliver_compliance()
    sent = await TerminationService.get(reference)
    assert sent["mail"]["state"] == "sent" and sent["period"]["basis"] == "mail"
    assert await ModerationService.terminations() == 0
    mirrored = await publisher(s.publisher)
    assert mirrored.termination_effective_at is not None
    assert mirrored.termination_effective_at - now() > timedelta(days=ModerationService.notice_days - 1)
    assert await TerminationService.badge(s.seller) == ("ocean", 1)

    async with db.async_executor(model=Declaration) as e:
        await e.exec(update(Declaration).where(Declaration.reference == reference)
                     .values(effective_at=now() - timedelta(minutes=1)), scalars=False)
    assert await ModerationService.terminations() == 1
    assert (await publisher(s.publisher)).status == SCHEDULED
    assert [item["key"] for item in outbox["pushes"]][-1] == "OCEAN_PUSH_TERMINATION_EFFECTIVE"
    mine = await TerminationService.mine(s.seller, "de")
    assert mine[0]["reference"] == reference and mine[0]["acknowledgement_required"] is True
    acknowledged = await TerminationService.acknowledge(s.seller, reference, "web", "de")
    assert acknowledged["repeated"] is False and await TerminationService.badge(s.seller) == ("ocean", 0)


async def test_a_failed_mail_waits_for_the_acknowledgement_in_the_app(fluid, quiet, outbox):
    from additives.ocean.services import ModerationService, TerminationService
    admin = await admin_uid()
    s = await seed()
    outbox["fail"].add(await seller_email(s.seller))
    announced = await ModerationService.announce_termination(admin, "publisher", s.publisher, "Vertragsverstoß")
    reference = announced["termination_reference"]
    await deliver_compliance()
    failed = await TerminationService.get(reference)
    assert failed["mail"]["state"] == "failed" and failed["period"]["started_at"] is None
    assert await ModerationService.terminations() == 0
    assert (await publisher(s.publisher)).termination_effective_at is None
    mine = await TerminationService.mine(s.seller, "de")
    assert mine[0]["text"]["announced"] is True and "Kündigungsfrist" in " ".join(mine[0]["text"]["paragraphs"])
    assert "grounds" not in mine[0] and "timeline" not in mine[0]

    acknowledged = await TerminationService.acknowledge(s.seller, reference, "app", "de")
    assert acknowledged["period"]["basis"] == "acknowledgement" and acknowledged["repeated"] is False
    assert await until(lambda: _effective(s.publisher))
    repeated = await TerminationService.acknowledge(s.seller, reference, "web", "de")
    assert repeated["repeated"] is True and repeated["period"] == acknowledged["period"]
    assert await TerminationService.badge(s.seller) == ("ocean", 0)
    with pytest.raises(HTTPException) as exc:
        await TerminationService.acknowledge(s.seller + 999, reference, "app", "de")
    assert exc.value.status_code in (404, 503)


async def _effective(identifier: int) -> bool:
    return (await publisher(identifier)).termination_effective_at is not None
