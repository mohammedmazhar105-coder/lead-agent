"""Lifecycle tests for the extended outreach capabilities.

Covers editing, regeneration, bulk review, campaign state transitions, queueing,
replies/bounces, hourly limits, quiet hours, retries and duplicate-send
prevention. Everything runs against the offline fake provider.
"""

from __future__ import annotations

from app.config.settings import Settings
from app.database.db import Database
from app.database.repository import Repository
from app.models import Business, Confidence, Signal, SignalCategory
from app.outreach import service
from app.outreach.models import (
    CampaignStatus,
    DraftStatus,
    MessagePurpose,
    SendAttempt,
    SendStatus,
)
from app.outreach.providers import EmailProvider, FakeEmailProvider, OutgoingMessage, SendResult
from app.outreach.store import OutreachStore

_LEGACY_DRAFTS_DDL = """
CREATE TABLE outreach_drafts (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id          INTEGER NOT NULL
        REFERENCES outreach_campaigns(id) ON DELETE CASCADE,
    business_id          INTEGER NOT NULL
        REFERENCES businesses(id) ON DELETE CASCADE,
    recipient_email      TEXT NOT NULL DEFAULT '',
    recipient_email_norm TEXT NOT NULL DEFAULT '',
    recipient_source     TEXT NOT NULL DEFAULT '',
    subject              TEXT NOT NULL DEFAULT '',
    body                 TEXT NOT NULL DEFAULT '',
    status               TEXT NOT NULL CHECK (
        status IN ('DRAFT','APPROVED','REJECTED','SENT','FAILED','SUPPRESSED')),
    model                TEXT NOT NULL DEFAULT '',
    confidence           TEXT NOT NULL CHECK (
        confidence IN ('VERIFIED','INFERRED','UNKNOWN')),
    weakness_summary     TEXT NOT NULL DEFAULT '',
    evidence_json        TEXT NOT NULL DEFAULT '[]',
    validation_json      TEXT NOT NULL DEFAULT '[]',
    ungrounded_json      TEXT NOT NULL DEFAULT '[]',
    created_at           TEXT NOT NULL DEFAULT '',
    updated_at           TEXT NOT NULL DEFAULT '',
    approved_at          TEXT NOT NULL DEFAULT '',
    sent_at              TEXT NOT NULL DEFAULT '',
    UNIQUE (campaign_id, business_id)
);
"""


_PRE_FOLLOWUP_DRAFTS_DDL = """
CREATE TABLE outreach_drafts (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id          INTEGER NOT NULL
        REFERENCES outreach_campaigns(id) ON DELETE CASCADE,
    business_id          INTEGER NOT NULL
        REFERENCES businesses(id) ON DELETE CASCADE,
    recipient_email      TEXT NOT NULL DEFAULT '',
    recipient_email_norm TEXT NOT NULL DEFAULT '',
    recipient_source     TEXT NOT NULL DEFAULT '',
    subject              TEXT NOT NULL DEFAULT '',
    body                 TEXT NOT NULL DEFAULT '',
    status               TEXT NOT NULL CHECK (
        status IN ('DRAFT','QUEUED','APPROVED','REJECTED','SENT','FAILED',
                   'SUPPRESSED','REPLIED','BOUNCED')),
    model                TEXT NOT NULL DEFAULT '',
    confidence           TEXT NOT NULL CHECK (
        confidence IN ('VERIFIED','INFERRED','UNKNOWN')),
    weakness_summary     TEXT NOT NULL DEFAULT '',
    evidence_json        TEXT NOT NULL DEFAULT '[]',
    validation_json      TEXT NOT NULL DEFAULT '[]',
    ungrounded_json      TEXT NOT NULL DEFAULT '[]',
    created_at           TEXT NOT NULL DEFAULT '',
    updated_at           TEXT NOT NULL DEFAULT '',
    approved_at          TEXT NOT NULL DEFAULT '',
    sent_at              TEXT NOT NULL DEFAULT '',
    edited_at            TEXT NOT NULL DEFAULT '',
    queued_at            TEXT NOT NULL DEFAULT '',
    replied_at           TEXT NOT NULL DEFAULT '',
    bounced_at           TEXT NOT NULL DEFAULT '',
    UNIQUE (campaign_id, business_id)
);
"""


# Campaigns + send attempts as they exist on disk *before* a migration runs.
# Provided so a legacy database can hold a recorded send attempt that the
# drafts rebuild must not orphan.
_LEGACY_SEND_SUPPORT_DDL = """
CREATE TABLE outreach_campaigns (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL DEFAULT '',
    goal          TEXT NOT NULL DEFAULT '',
    offer         TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL CHECK (
        status IN ('DRAFT','ACTIVE','PAUSED','COMPLETED','CANCELLED')),
    sender_name   TEXT NOT NULL DEFAULT '',
    sender_email  TEXT NOT NULL DEFAULT '',
    reply_to      TEXT NOT NULL DEFAULT '',
    daily_limit   INTEGER NOT NULL DEFAULT 0,
    approved      INTEGER NOT NULL DEFAULT 0,
    approved_at   TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL DEFAULT '',
    updated_at    TEXT NOT NULL DEFAULT ''
);
CREATE TABLE outreach_send_attempts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id    INTEGER NOT NULL
        REFERENCES outreach_drafts(id) ON DELETE CASCADE,
    campaign_id INTEGER NOT NULL
        REFERENCES outreach_campaigns(id) ON DELETE CASCADE,
    provider    TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL CHECK (status IN ('SENT','FAILED','BLOCKED')),
    message_id  TEXT NOT NULL DEFAULT '',
    error       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT ''
);
"""


def _seed(repository: Repository, *, key: str = "call_to_book", slug: str = "acme") -> int:
    business, _ = repository.upsert_business(
        Business(
            name=f"{slug.title()} Spa",
            website=f"https://{slug}.example",
            domain=f"{slug}.example",
            city="Austin",
            country="US",
            category="med spa",
            source="test",
        )
    )
    assert business.id is not None
    repository.add_signal(
        Signal(
            business_id=business.id,
            category=SignalCategory.OPERATIONAL,
            key=key,
            value="yes",
            evidence=f"{key} observed on the website",
            confidence=Confidence.VERIFIED,
            source_url=f"https://{slug}.example",
            source_type="website",
        )
    )
    return business.id


def _store() -> tuple[OutreachStore, Repository]:
    database = Database(":memory:")
    database.initialize()
    return OutreachStore(database), Repository(database)


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "outreach_sending_enabled": True,
        "outreach_provider": "fake",
        "outreach_sender_name": "Alex",
        "outreach_sender_email": "founder@oppleai.com",
        "outreach_physical_address": "1 Test St, Austin, TX",
        "outreach_unsubscribe_base_url": "https://oppleai.com/u",
        "outreach_unsubscribe_secret": "test-unsubscribe-secret",
        "outreach_daily_limit": 50,
        "outreach_send_max_retries": 0,
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def _draft_ready(store: OutreachStore, repository: Repository, **kw: object):
    business_id = _seed(repository, **kw)  # type: ignore[arg-type]
    campaign = service.create_campaign(store, name="C", offer="booking automation")
    draft = service.generate_drafts(
        store, repository, _settings(), campaign.id, [business_id]
    )[0]
    assert draft.id is not None
    service.import_recipient(store, draft.id, f"owner{draft.id}@acme.example")
    return campaign, draft


class _FlakyProvider(EmailProvider):
    """Fails retryably ``fail_times`` times, then succeeds."""

    name = "fake"

    def __init__(self, fail_times: int) -> None:
        self.fail_times = fail_times
        self.calls = 0

    def send(self, message: OutgoingMessage) -> SendResult:
        self.calls += 1
        if self.calls <= self.fail_times:
            return SendResult(status=SendStatus.FAILED, error="timeout", retryable=True)
        return SendResult(status=SendStatus.SENT, message_id=f"ok-{self.calls}")


def test_edit_draft_revalidates_and_returns_to_review():
    store, repository = _store()
    campaign, draft = _draft_ready(store, repository)
    service.approve_draft(store, _settings(), draft.id)

    edited = service.edit_draft(
        store,
        repository,
        _settings(),
        draft.id,
        subject="A better subject",
        body="Hello there, " + "x" * 200,
    )
    assert edited.status is DraftStatus.DRAFT
    assert edited.subject == "A better subject"
    assert edited.edited_at
    # Editing reset approval, so a re-approval is required before sending.
    reapproved = service.approve_draft(store, _settings(), draft.id)
    assert reapproved.status is DraftStatus.APPROVED


def test_edit_draft_flags_banned_language():
    store, repository = _store()
    _, draft = _draft_ready(store, repository)
    edited = service.edit_draft(
        store,
        repository,
        _settings(),
        draft.id,
        subject="Quick question",
        body="This is guaranteed to work and will make money for you. " + "y" * 120,
    )
    assert any("banned" in problem for problem in edited.validation)
    # Approval is blocked while validation problems remain.
    try:
        service.approve_draft(store, _settings(), draft.id)
    except ValueError as exc:
        assert "validation" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError for invalid edited draft")


def test_edit_refused_once_sent():
    store, repository = _store()
    campaign, draft = _draft_ready(store, repository)
    service.approve_draft(store, _settings(), draft.id)
    service.approve_campaign(store, campaign.id)
    service.record_permission(
        store,
        email="owner1@acme.example",
        basis="CONSENT",
        evidence="Signed marketing consent form dated 2026-05-01",
        evidence_source="consent_form",
        recorded_by="operator:alex",
    )
    service.send_campaign(store, _settings(), campaign.id, provider=FakeEmailProvider())

    try:
        service.edit_draft(store, repository, _settings(), draft.id, subject="s", body="b")
    except ValueError as exc:
        assert "cannot be edited" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError editing a sent draft")


def test_regenerate_updates_content_keeps_id():
    store, repository = _store()
    _, draft = _draft_ready(store, repository)
    original_subject = draft.subject
    regenerated = service.regenerate_draft(store, repository, _settings(), draft.id)
    assert regenerated.id == draft.id
    assert regenerated.status is DraftStatus.DRAFT
    assert regenerated.subject == original_subject  # deterministic template
    assert (regenerated.evidence)


def test_bulk_review_approves_and_rejects_without_sending():
    store, repository = _store()
    first_business = _seed(repository, slug="acme")
    second_business = _seed(repository, key="manual_booking_language", slug="bloom")
    campaign = service.create_campaign(store, name="Bulk")
    drafts = service.generate_drafts(
        store, repository, _settings(), campaign.id, [first_business, second_business]
    )
    ids = [d.id for d in drafts]
    for draft_id in ids:
        service.import_recipient(store, draft_id, f"owner{draft_id}@acme.example")

    approve_results = service.bulk_review(
        store, _settings(), [ids[0]], action="approve"
    )
    assert approve_results[0]["ok"] is True
    reject_results = service.bulk_review(store, _settings(), [ids[1]], action="reject")
    assert reject_results[0]["ok"] is True

    assert store.get_draft(ids[0]).status is DraftStatus.APPROVED  # type: ignore[union-attr]
    assert store.get_draft(ids[1]).status is DraftStatus.REJECTED  # type: ignore[union-attr]
    # Bulk review never sends; no attempts were recorded.
    assert store.attempts_for_draft(ids[0]) == []

    # A bad id is reported, not fatal to the batch.
    missing = service.bulk_review(store, _settings(), [999], action="approve")
    assert missing[0]["ok"] is False
    assert missing[0]["error"] == "not found"


def test_campaign_pause_blocks_send_and_cancel_is_final():
    store, repository = _store()
    campaign, draft = _draft_ready(store, repository)
    service.approve_draft(store, _settings(), draft.id)
    service.approve_campaign(store, campaign.id)

    paused = service.set_campaign_status(store, campaign.id, CampaignStatus.PAUSED)
    assert paused.status is CampaignStatus.PAUSED
    try:
        service.send_campaign(store, _settings(), campaign.id, provider=FakeEmailProvider())
    except ValueError as exc:
        assert "PAUSED" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError sending a paused campaign")

    resumed = service.set_campaign_status(store, campaign.id, CampaignStatus.ACTIVE)
    assert resumed.status is CampaignStatus.ACTIVE
    cancelled = service.set_campaign_status(store, campaign.id, CampaignStatus.CANCELLED)
    assert cancelled.status is CampaignStatus.CANCELLED
    try:
        service.set_campaign_status(store, campaign.id, CampaignStatus.ACTIVE)
    except ValueError as exc:
        assert "cannot be changed" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError reviving a cancelled campaign")


def test_queue_then_send_picks_up_queued_drafts():
    store, repository = _store()
    campaign, draft = _draft_ready(store, repository)
    service.approve_draft(store, _settings(), draft.id)
    service.approve_campaign(store, campaign.id)

    queued = service.queue_campaign(store, campaign.id)
    assert [d.status for d in queued] == [DraftStatus.QUEUED]
    service.record_permission(
        store,
        email="owner1@acme.example",
        basis="CONSENT",
        evidence="Signed marketing consent form dated 2026-05-01",
        evidence_source="consent_form",
        recorded_by="operator:alex",
    )

    attempts = service.send_campaign(
        store, _settings(), campaign.id, provider=FakeEmailProvider()
    )
    assert attempts[0].status is SendStatus.SENT
    assert store.get_draft(draft.id).status is DraftStatus.SENT  # type: ignore[union-attr]


def test_hourly_limit_blocks_extra_sends():
    store, repository = _store()
    first = _seed(repository, slug="acme")
    second = _seed(repository, key="manual_booking_language", slug="bloom")
    campaign = service.create_campaign(store, name="C")
    drafts = service.generate_drafts(
        store, repository, _settings(), campaign.id, [first, second]
    )
    for draft in drafts:
        assert draft.id is not None
        service.import_recipient(store, draft.id, f"owner{draft.id}@acme.example")
        service.approve_draft(store, _settings(), draft.id)
    service.approve_campaign(store, campaign.id)
    for draft in drafts:
        service.record_permission(
            store,
            email=f"owner{draft.id}@acme.example",
            basis="CONSENT",
            evidence="Signed marketing consent form dated 2026-05-01",
            evidence_source="consent_form",
            recorded_by="operator:alex",
        )

    attempts = service.send_campaign(
        store,
        _settings(outreach_hourly_limit=1),
        campaign.id,
        provider=FakeEmailProvider(),
        now="2026-10-14T12:00:00+00:00",
    )
    statuses = sorted(a.status for a in attempts)
    assert statuses == [SendStatus.BLOCKED, SendStatus.SENT]
    assert any("hourly limit" in a.error for a in attempts)


def test_quiet_hours_block_send():
    store, repository = _store()
    campaign, draft = _draft_ready(store, repository)
    service.approve_draft(store, _settings(), draft.id)
    service.approve_campaign(store, campaign.id)

    try:
        service.send_campaign(
            store,
            _settings(
                outreach_quiet_hours_start=0,
                outreach_quiet_hours_end=23,
                outreach_timezone="UTC",
            ),
            campaign.id,
            provider=FakeEmailProvider(),
            now="2026-10-14T10:00:00+00:00",
        )
    except ValueError as exc:
        assert "quiet hours" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError during quiet hours")

    # Outside quiet hours the send proceeds (marketing permission on record).
    service.record_permission(
        store,
        email="owner1@acme.example",
        basis="CONSENT",
        evidence="Signed marketing consent form dated 2026-05-01",
        evidence_source="consent_form",
        recorded_by="operator:alex",
    )
    attempts = service.send_campaign(
        store,
        _settings(
            outreach_quiet_hours_start=9,
            outreach_quiet_hours_end=17,
            outreach_timezone="UTC",
        ),
        campaign.id,
        provider=FakeEmailProvider(),
        now="2026-10-14T20:00:00+00:00",
    )
    assert attempts[0].status is SendStatus.SENT


def test_transient_failure_is_retried_then_succeeds():
    store, repository = _store()
    campaign, draft = _draft_ready(store, repository)
    service.approve_draft(store, _settings(), draft.id)
    service.approve_campaign(store, campaign.id)
    service.record_permission(
        store,
        email="owner1@acme.example",
        basis="CONSENT",
        evidence="Signed marketing consent form dated 2026-05-01",
        evidence_source="consent_form",
        recorded_by="operator:alex",
    )

    provider = _FlakyProvider(fail_times=2)
    slept: list[float] = []
    attempts = service.send_campaign(
        store,
        _settings(outreach_send_max_retries=3, outreach_retry_backoff_seconds=0.5),
        campaign.id,
        provider=provider,
        sleep=slept.append,
    )
    assert attempts[0].status is SendStatus.SENT
    assert provider.calls == 3
    assert slept == [0.5, 1.0]


def test_duplicate_send_attempts_are_skipped():
    store, repository = _store()
    campaign, draft = _draft_ready(store, repository)
    service.approve_draft(store, _settings(), draft.id)
    service.approve_campaign(store, campaign.id)
    # Force the draft back to APPROVED while a SENT attempt already exists.
    store.add_send_attempt(
        SendAttempt(
            draft_id=draft.id, campaign_id=campaign.id, provider="fake",
            status=SendStatus.SENT, message_id="prior",
        )
    )
    service.send_campaign(store, _settings(), campaign.id, provider=FakeEmailProvider())

    events = {event.event_type for event in store.list_audit()}
    assert "send_skipped_duplicate" in events


def test_mark_replied_and_bounced_suppress_recipient():
    store, repository = _store()
    campaign, draft = _draft_ready(store, repository)
    service.approve_draft(store, _settings(), draft.id)
    service.approve_campaign(store, campaign.id)
    service.send_campaign(store, _settings(), campaign.id, provider=FakeEmailProvider())

    replied = service.mark_replied(store, draft.id, note="asked for pricing")
    assert replied.status is DraftStatus.REPLIED
    assert replied.replied_at
    assert store.is_suppressed("owner" + str(draft.id) + "@acme.example")

    # A second terminal marking on the same draft is refused.
    try:
        service.mark_bounced(store, draft.id)
    except ValueError as exc:
        assert "already" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError re-marking a replied draft")


def test_bounce_marks_and_suppresses():
    store, repository = _store()
    campaign, draft = _draft_ready(store, repository)
    service.approve_draft(store, _settings(), draft.id)
    service.approve_campaign(store, campaign.id)
    service.send_campaign(store, _settings(), campaign.id, provider=FakeEmailProvider())

    bounced = service.mark_bounced(store, draft.id, note="mailbox full")
    assert bounced.status is DraftStatus.BOUNCED
    assert bounced.bounced_at
    assert store.is_suppressed("owner" + str(draft.id) + "@acme.example")


def test_legacy_schema_is_migrated_additively():
    database = Database(":memory:")
    database.connection.execute("PRAGMA foreign_keys = OFF")
    database.connection.executescript(_LEGACY_DRAFTS_DDL)
    database.connection.execute(
        """
        INSERT INTO outreach_drafts (
            id, campaign_id, business_id, recipient_email, subject, body, status,
            confidence, created_at, updated_at
        ) VALUES (1, 5, 7, 'old@example.com', 'Old subject', 'Old body', 'DRAFT',
                  'UNKNOWN', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')
        """
    )
    database.connection.commit()

    database.initialize()

    store = OutreachStore(database)
    migrated = store.get_draft(1)
    assert migrated is not None
    # Original values survive the rebuild.
    assert migrated.subject == "Old subject"
    assert migrated.body == "Old body"
    assert migrated.recipient_email == "old@example.com"
    # New columns exist with their defaults.
    assert migrated.edited_at == "" and migrated.replied_at == "" and migrated.bounced_at == ""
    # The purpose column added in schema v3 defaults conservative: marketing.
    assert migrated.purpose is MessagePurpose.MARKETING
    # New statuses are now accepted by the rebuilt CHECK constraint.
    updated = store.set_draft_status(1, DraftStatus.REPLIED, replied_at="2026-02-01T00:00:00+00:00")
    assert updated is not None and updated.status is DraftStatus.REPLIED

    # Running initialize again is a no-op (idempotent).
    database.initialize()
    assert store.get_draft(1) is not None


def test_schema_behind_only_by_followup_columns_is_migrated():
    """A drafts table missing just the follow-up columns is upgraded in place.

    This exercises the dynamic column intersection: the table already has the
    extended statuses and ``edited_at``, so only ``step``/``follow_up_of``/
    ``due_at`` are new. Existing rows must survive with the new columns taking
    their defaults.
    """
    database = Database(":memory:")
    database.connection.execute("PRAGMA foreign_keys = OFF")
    database.connection.executescript(_PRE_FOLLOWUP_DRAFTS_DDL)
    database.connection.execute(
        """
        INSERT INTO outreach_drafts (
            id, campaign_id, business_id, recipient_email, subject, body, status,
            confidence, created_at, updated_at, edited_at
        ) VALUES (1, 5, 7, 'old@example.com', 'Old subject', 'Old body', 'SENT',
                  'INFERRED', '2026-01-01T00:00:00+00:00',
                  '2026-01-02T00:00:00+00:00', '2026-01-02T00:00:00+00:00')
        """
    )
    database.connection.commit()

    database.initialize()

    store = OutreachStore(database)
    migrated = store.get_draft(1)
    assert migrated is not None
    assert migrated.subject == "Old subject"
    assert migrated.status is DraftStatus.SENT
    assert migrated.edited_at == "2026-01-02T00:00:00+00:00"
    # Follow-up columns exist with their defaults.
    assert migrated.step == 0
    assert migrated.follow_up_of is None
    assert migrated.due_at == ""

    # A second initialize stays a no-op.
    database.initialize()
    assert store.get_draft(1) is not None


def test_migration_keeps_send_attempt_foreign_key_resolvable():
    """A pre-follow-up database that already recorded a send attempt migrates
    without orphaning the ``outreach_send_attempts`` foreign key.

    SQLite's modern ``ALTER TABLE ... RENAME`` rewrites other tables'
    ``REFERENCES`` clauses, so renaming the drafts table to a temporary name
    pointed ``outreach_send_attempts.draft_id`` at ``outreach_drafts_legacy`` --
    a table dropped at the end of the migration. On an upgraded database the
    next send attempt then failed with ``no such table:
    main.outreach_drafts_legacy``.
    """
    database = Database(":memory:")
    database.connection.execute("PRAGMA foreign_keys = OFF")
    database.connection.executescript(_PRE_FOLLOWUP_DRAFTS_DDL)
    database.connection.executescript(_LEGACY_SEND_SUPPORT_DDL)
    database.connection.execute(
        "INSERT INTO outreach_campaigns (id, name, status) VALUES (5, 'c', 'ACTIVE')"
    )
    database.connection.execute(
        """
        INSERT INTO outreach_drafts (
            id, campaign_id, business_id, recipient_email, subject, body, status,
            confidence, created_at, updated_at
        ) VALUES (1, 5, 7, 'old@example.com', 'Old subject', 'Old body', 'SENT',
                  'INFERRED', '2026-01-01T00:00:00+00:00',
                  '2026-01-01T00:00:00+00:00')
        """
    )
    database.connection.execute(
        """
        INSERT INTO outreach_send_attempts (id, draft_id, campaign_id, status)
        VALUES (1, 1, 5, 'SENT')
        """
    )
    database.connection.commit()

    database.initialize()

    store = OutreachStore(database)
    # The pre-existing attempt survives the rebuild...
    assert [attempt.id for attempt in store.attempts_for_draft(1)] == [1]
    # ...and the foreign key still resolves, so a new attempt can be recorded.
    recorded = store.add_send_attempt(
        SendAttempt(draft_id=1, campaign_id=5, provider="fake", status=SendStatus.SENT)
    )
    assert recorded.id is not None
