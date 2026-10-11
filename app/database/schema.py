"""SQLite schema for Lead Agent Phase 1."""

from __future__ import annotations

SCHEMA_SQL = """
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
"""
