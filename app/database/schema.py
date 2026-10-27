"""SQLite schema for Lead Agent."""

from __future__ import annotations

# On-disk schema version, recorded in SQLite's ``user_version`` pragma by
# :class:`app.database.db.Database`. Bump when ``SCHEMA_SQL`` or a migration
# changes the layout so a stale database is detected instead of misread.
# v4: added ``contacts`` and ``contact_discoveries`` (email discovery).
# v5: added ``outreach_drafts.analysis_json`` (grounded sales strategy/analysis).
# v6: added ``outreach_drafts.approved_content_hash`` (exact-version approval).
# v7: added ``outreach_outcomes`` (manual booking/attendance/conversion record).
SCHEMA_VERSION = 7

# The current ``outreach_drafts`` table and its indexes are defined once here.
# ``SCHEMA_SQL`` splices them in below, and :mod:`app.database.db` reuses
# :func:`outreach_drafts_ddl` to rebuild the table inside an explicit SQLite
# transaction during a concurrent migration (``executescript`` cannot be used
# there because it commits any open transaction first). ``__TABLE__`` is a
# placeholder so the rebuild can create the identical table under a temporary
# name before promoting it.
_OUTREACH_DRAFTS_TABLE = """CREATE TABLE IF NOT EXISTS __TABLE__ (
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
    analysis_json        TEXT NOT NULL DEFAULT '{}',
    created_at           TEXT NOT NULL DEFAULT '',
    updated_at           TEXT NOT NULL DEFAULT '',
    approved_at          TEXT NOT NULL DEFAULT '',
    approved_content_hash TEXT NOT NULL DEFAULT '',
    sent_at              TEXT NOT NULL DEFAULT '',
    edited_at            TEXT NOT NULL DEFAULT '',
    queued_at            TEXT NOT NULL DEFAULT '',
    replied_at           TEXT NOT NULL DEFAULT '',
    bounced_at           TEXT NOT NULL DEFAULT '',
    step                 INTEGER NOT NULL DEFAULT 0,
    follow_up_of         INTEGER,
    due_at               TEXT NOT NULL DEFAULT '',
    purpose              TEXT NOT NULL DEFAULT 'MARKETING' CHECK (
        purpose IN ('MARKETING','TRANSACTIONAL')),
    UNIQUE (campaign_id, business_id, step)
)"""

_OUTREACH_DRAFTS_INDEXES = """CREATE INDEX IF NOT EXISTS idx_outreach_drafts_campaign
    ON outreach_drafts(campaign_id);
CREATE INDEX IF NOT EXISTS idx_outreach_drafts_status
    ON outreach_drafts(status);
CREATE INDEX IF NOT EXISTS idx_outreach_drafts_business
    ON outreach_drafts(business_id);
CREATE INDEX IF NOT EXISTS idx_outreach_drafts_follow_up
    ON outreach_drafts(follow_up_of);"""


def outreach_drafts_ddl(table: str = "outreach_drafts") -> str:
    """Return the current ``outreach_drafts`` CREATE TABLE for ``table``."""
    return _OUTREACH_DRAFTS_TABLE.replace("__TABLE__", table)


def outreach_drafts_index_statements() -> tuple[str, ...]:
    """Return the ``outreach_drafts`` index DDL as individual statements."""
    return tuple(
        statement.strip()
        for statement in _OUTREACH_DRAFTS_INDEXES.split(";")
        if statement.strip()
    )


_SCHEMA_TEMPLATE = """
CREATE TABLE IF NOT EXISTS businesses (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL DEFAULT '',
    name_norm     TEXT NOT NULL DEFAULT '',
    website       TEXT NOT NULL DEFAULT '',
    domain        TEXT NOT NULL DEFAULT '',
    domain_norm   TEXT NOT NULL DEFAULT '',
    phone         TEXT NOT NULL DEFAULT '',
    phone_norm    TEXT NOT NULL DEFAULT '',
    phone_last10  TEXT NOT NULL DEFAULT '',
    address       TEXT NOT NULL DEFAULT '',
    address_norm  TEXT NOT NULL DEFAULT '',
    city          TEXT NOT NULL DEFAULT '',
    city_norm     TEXT NOT NULL DEFAULT '',
    region        TEXT NOT NULL DEFAULT '',
    country       TEXT NOT NULL DEFAULT '',
    category      TEXT NOT NULL DEFAULT '',
    source        TEXT NOT NULL DEFAULT '',
    source_url    TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL DEFAULT '',
    updated_at    TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_businesses_domain ON businesses(domain_norm);
CREATE INDEX IF NOT EXISTS idx_businesses_phone  ON businesses(phone_norm);
CREATE INDEX IF NOT EXISTS idx_businesses_phone10 ON businesses(phone_last10);
CREATE INDEX IF NOT EXISTS idx_businesses_name_city ON businesses(name_norm, city_norm);
CREATE INDEX IF NOT EXISTS idx_businesses_address_city ON businesses(address_norm, city_norm);

CREATE TABLE IF NOT EXISTS locations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
    name        TEXT NOT NULL DEFAULT '',
    address     TEXT NOT NULL DEFAULT '',
    city        TEXT NOT NULL DEFAULT '',
    region      TEXT NOT NULL DEFAULT '',
    country     TEXT NOT NULL DEFAULT '',
    latitude    REAL,
    longitude   REAL,
    source_url  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_locations_business ON locations(business_id);

CREATE TABLE IF NOT EXISTS sources (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
    source_type TEXT NOT NULL DEFAULT '',
    source_url  TEXT NOT NULL DEFAULT '',
    provider    TEXT NOT NULL DEFAULT '',
    summary     TEXT NOT NULL DEFAULT '',
    retrieved_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_sources_business ON sources(business_id);

CREATE TABLE IF NOT EXISTS signals (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
    source_id   INTEGER REFERENCES sources(id) ON DELETE SET NULL,
    category    TEXT NOT NULL CHECK (category IN ('identity','scale','operational','buying')),
    key         TEXT NOT NULL,
    value       TEXT NOT NULL DEFAULT '',
    evidence    TEXT NOT NULL DEFAULT '',
    confidence  TEXT NOT NULL CHECK (confidence IN ('VERIFIED','INFERRED','UNKNOWN')),
    source_url  TEXT NOT NULL DEFAULT '',
    source_type TEXT NOT NULL DEFAULT '',
    observed_at TEXT NOT NULL DEFAULT '',
    UNIQUE (business_id, key, source_url)
);
CREATE INDEX IF NOT EXISTS idx_signals_business ON signals(business_id);

CREATE TABLE IF NOT EXISTS lead_scores (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id   INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
    total         INTEGER NOT NULL DEFAULT 0,
    classification TEXT NOT NULL CHECK (
        classification IN ('HOT','WARM','POSSIBLE','LOW PRIORITY')),
    fit           INTEGER NOT NULL DEFAULT 0,
    complexity    INTEGER NOT NULL DEFAULT 0,
    automation    INTEGER NOT NULL DEFAULT 0,
    buying        INTEGER NOT NULL DEFAULT 0,
    contributions_json TEXT NOT NULL DEFAULT '[]',
    scored_at     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_lead_scores_business ON lead_scores(business_id);

CREATE TABLE IF NOT EXISTS opportunities (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id   INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
    analysis_type TEXT NOT NULL CHECK (analysis_type IN ('rule','ai')),
    pain_points_json TEXT NOT NULL DEFAULT '[]',
    opportunities_json TEXT NOT NULL DEFAULT '[]',
    recommended_solution TEXT NOT NULL DEFAULT '',
    recommended_package TEXT NOT NULL DEFAULT '',
    package_price_usd INTEGER NOT NULL DEFAULT 0,
    estimated_monthly_value_usd INTEGER NOT NULL DEFAULT 0,
    confidence    TEXT NOT NULL CHECK (confidence IN ('VERIFIED','INFERRED','UNKNOWN')),
    reasoning     TEXT NOT NULL DEFAULT '',
    ungrounded_json TEXT NOT NULL DEFAULT '[]',
    created_at    TEXT NOT NULL DEFAULT '',
    UNIQUE (business_id, analysis_type)
);
CREATE INDEX IF NOT EXISTS idx_opportunities_business ON opportunities(business_id);

CREATE TABLE IF NOT EXISTS research_outcomes (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id   INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
    source_url    TEXT NOT NULL DEFAULT '',
    outcome       TEXT NOT NULL CHECK (
        outcome IN ('success','no_extractable_text','failure','skipped_no_website')),
    pages_fetched INTEGER NOT NULL DEFAULT 0,
    signals_added INTEGER NOT NULL DEFAULT 0,
    reason        TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_research_outcomes_business
    ON research_outcomes(business_id);

-- --- Contact discovery: decision-makers and public-source emails ----------
-- Read-mostly data written only by the contact discovery service. No email
-- is ever invented: VERIFIED means "observed published on a named source"
-- (see the evidence quote), INFERRED marks pattern/provider suggestions that
-- require review, INVALID marks addresses reported unusable. Unknown/invalid
-- addresses are never used as outreach recipients.

CREATE TABLE IF NOT EXISTS contacts (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id        INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
    full_name          TEXT NOT NULL DEFAULT '',
    name_norm          TEXT NOT NULL DEFAULT '',
    title              TEXT NOT NULL DEFAULT '',
    role_tier          INTEGER NOT NULL DEFAULT 6,
    company_affiliation TEXT NOT NULL DEFAULT '',
    email              TEXT NOT NULL DEFAULT '',
    email_norm         TEXT NOT NULL DEFAULT '',
    email_status       TEXT NOT NULL DEFAULT 'UNKNOWN' CHECK (
        email_status IN ('VERIFIED','INFERRED','UNKNOWN','INVALID')),
    confidence         TEXT NOT NULL DEFAULT 'UNKNOWN' CHECK (
        confidence IN ('VERIFIED','INFERRED','UNKNOWN')),
    provider           TEXT NOT NULL DEFAULT 'website',
    source_url         TEXT NOT NULL DEFAULT '',
    evidence           TEXT NOT NULL DEFAULT '',
    checked_at         TEXT NOT NULL DEFAULT '',
    created_at         TEXT NOT NULL DEFAULT '',
    updated_at         TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_contacts_identity
    ON contacts(business_id, name_norm, email_norm);
CREATE INDEX IF NOT EXISTS idx_contacts_business ON contacts(business_id);
CREATE INDEX IF NOT EXISTS idx_contacts_email ON contacts(email_norm);

CREATE TABLE IF NOT EXISTS contact_discoveries (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id    INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
    provider       TEXT NOT NULL DEFAULT '',
    reason         TEXT NOT NULL DEFAULT '',
    contacts_found INTEGER NOT NULL DEFAULT 0,
    emails_found   INTEGER NOT NULL DEFAULT 0,
    checked_at     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_contact_discoveries_business
    ON contact_discoveries(business_id);

-- --- Outreach: email research, drafting, review/approval and sending -------
-- Draft-first by design: rows are created, reviewed and approved locally.
-- Nothing here sends on its own; sending is an explicit, audited action that
-- is disabled unless configured, and always records a send_attempt.

CREATE TABLE IF NOT EXISTS outreach_campaigns (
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

__OUTREACH_DRAFTS_BLOCK__

-- Manually recorded meeting/outcome trail for a sent draft. No calendar, CRM
-- or inbound-mail integration exists, so every row is operator-entered with a
-- reference. UNKNOWN attendance/conversion means "not recorded", never "no".
CREATE TABLE IF NOT EXISTS outreach_outcomes (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id         INTEGER NOT NULL UNIQUE
        REFERENCES outreach_drafts(id) ON DELETE CASCADE,
    campaign_id      INTEGER NOT NULL
        REFERENCES outreach_campaigns(id) ON DELETE CASCADE,
    business_id      INTEGER NOT NULL
        REFERENCES businesses(id) ON DELETE CASCADE,
    booked_at        TEXT NOT NULL DEFAULT '',
    booking_evidence TEXT NOT NULL DEFAULT '',
    booking_source   TEXT NOT NULL DEFAULT '',
    attendance       TEXT NOT NULL DEFAULT 'UNKNOWN' CHECK (
        attendance IN ('UNKNOWN','ATTENDED','NO_SHOW')),
    attended_at      TEXT NOT NULL DEFAULT '',
    conversion       TEXT NOT NULL DEFAULT 'UNKNOWN' CHECK (
        conversion IN ('UNKNOWN','CONVERTED','NOT_CONVERTED')),
    converted_at     TEXT NOT NULL DEFAULT '',
    notes            TEXT NOT NULL DEFAULT '',
    recorded_by      TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL DEFAULT '',
    updated_at       TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_outreach_outcomes_campaign
    ON outreach_outcomes(campaign_id);
CREATE INDEX IF NOT EXISTS idx_outreach_outcomes_business
    ON outreach_outcomes(business_id);

CREATE TABLE IF NOT EXISTS outreach_suppression (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    email_norm  TEXT NOT NULL UNIQUE,
    reason      TEXT NOT NULL DEFAULT '',
    note        TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT ''
);

-- Documented permission (consent) to contact one address for one purpose. A
-- marketing send is refused unless a matching ACTIVE row exists. Rows are kept
-- (status WITHDRAWN) rather than deleted so the audit history is never lost.
CREATE TABLE IF NOT EXISTS outreach_permissions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    email_norm      TEXT NOT NULL,
    purpose         TEXT NOT NULL CHECK (purpose IN ('MARKETING','TRANSACTIONAL')),
    basis           TEXT NOT NULL CHECK (
        basis IN ('CONSENT','INBOUND_REQUEST','EXISTING_CUSTOMER','CONTRACT')),
    evidence        TEXT NOT NULL DEFAULT '',
    evidence_source TEXT NOT NULL DEFAULT '',
    recorded_by     TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL CHECK (status IN ('ACTIVE','WITHDRAWN')),
    created_at      TEXT NOT NULL DEFAULT '',
    updated_at      TEXT NOT NULL DEFAULT '',
    withdrawn_at    TEXT NOT NULL DEFAULT '',
    UNIQUE (email_norm, purpose)
);
CREATE INDEX IF NOT EXISTS idx_outreach_permissions_email
    ON outreach_permissions(email_norm);

CREATE TABLE IF NOT EXISTS outreach_send_attempts (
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
CREATE INDEX IF NOT EXISTS idx_outreach_attempts_draft
    ON outreach_send_attempts(draft_id);
CREATE INDEX IF NOT EXISTS idx_outreach_attempts_campaign
    ON outreach_send_attempts(campaign_id, created_at);

CREATE TABLE IF NOT EXISTS outreach_audit (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type  TEXT NOT NULL DEFAULT '',
    entity_type TEXT NOT NULL DEFAULT '',
    entity_id   INTEGER,
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_outreach_audit_entity
    ON outreach_audit(entity_type, entity_id);
"""

# Splice the single-source drafts DDL back into the full schema. The rebuild
# helper and this composition share ``_OUTREACH_DRAFTS_TABLE`` so the current
# layout can never drift between fresh creation and migration.
SCHEMA_SQL = _SCHEMA_TEMPLATE.replace(
    "__OUTREACH_DRAFTS_BLOCK__",
    outreach_drafts_ddl() + ";\n" + _OUTREACH_DRAFTS_INDEXES,
)

__all__ = [
    "SCHEMA_SQL",
    "SCHEMA_VERSION",
    "outreach_drafts_ddl",
    "outreach_drafts_index_statements",
]
