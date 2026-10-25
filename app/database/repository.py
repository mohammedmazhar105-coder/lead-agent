"""Repository: all SQL access for Lead Agent.

Every statement is parameterized; business logic (dedup rules) lives in
``app.database.dedup``.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

from app.database.db import Database
from app.database.dedup import (
    find_existing_id,
    match_keys,
    normalize_address,
    normalize_domain,
    normalize_name,
    normalize_phone,
    phone_last10,
)
from app.models import (
    AnalysisType,
    Business,
    Classification,
    Confidence,
    Contact,
    ContactDiscoveryRun,
    EmailStatus,
    LeadScore,
    Location,
    Opportunity,
    ResearchOutcome,
    ScoreContribution,
    Signal,
    SignalCategory,
    SourceRecord,
)


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# Merge order for stored email status: stronger evidence wins, and an
# authoritative INVALID always overrides a weaker observation (a known-bad
# address must never be masked by a later unconfirmed one).
_EMAIL_STATUS_RANK = {
    EmailStatus.UNKNOWN: 0,
    EmailStatus.INFERRED: 1,
    EmailStatus.VERIFIED: 2,
    EmailStatus.INVALID: 3,
}


class Repository:
    def __init__(self, database: Database) -> None:
        self.db = database

    @property
    def connection(self) -> sqlite3.Connection:
        return self.db.connection

    # --- businesses -----------------------------------------------------

    def upsert_business(self, business: Business) -> tuple[Business, bool]:
        """Insert unless an existing business matches an identity key.

        Returns ``(business, created)``. Existing records are not overwritten
        by discovery; use :meth:`update_business` for explicit updates.
        """
        keys = match_keys(business)
        existing_id = find_existing_id(self.connection, keys)
        if existing_id is not None:
            found = self.get_business(existing_id)
            assert found is not None
            return found, False

        now = utc_now()
        cursor = self.connection.execute(
            """
            INSERT INTO businesses (
                name, name_norm, website, domain, domain_norm,
                phone, phone_norm, phone_last10,
                address, address_norm, city, city_norm,
                region, country, category, source, source_url,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                business.name,
                normalize_name(business.name),
                business.website,
                normalize_domain(business.website) if not business.domain else business.domain,
                normalize_domain(business.domain or business.website),
                business.phone,
                normalize_phone(business.phone),
                phone_last10(business.phone),
                business.address,
                normalize_address(business.address),
                business.city,
                normalize_name(business.city),
                business.region,
                business.country,
                business.category,
                business.source,
                business.source_url,
                now,
                now,
            ),
        )
        self.connection.commit()
        assert cursor.lastrowid is not None
        created = self.get_business(int(cursor.lastrowid))
        assert created is not None
        return created, True

    def get_business(self, business_id: int) -> Business | None:
        row = self.connection.execute(
            "SELECT * FROM businesses WHERE id = ?", (business_id,)
        ).fetchone()
        return _row_to_business(row) if row else None

    def list_businesses(self, limit: int | None = None, offset: int = 0) -> list[Business]:
        sql = "SELECT * FROM businesses ORDER BY id"
        params: list[Any] = []
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])
        rows = self.connection.execute(sql, params).fetchall()
        return [_row_to_business(row) for row in rows]

    def update_business(self, business: Business) -> Business:
        if business.id is None:
            raise ValueError("business.id is required for update")
        now = utc_now()
        self.connection.execute(
            """
            UPDATE businesses SET
                name = ?, name_norm = ?, website = ?, domain = ?, domain_norm = ?,
                phone = ?, phone_norm = ?, phone_last10 = ?,
                address = ?, address_norm = ?, city = ?, city_norm = ?,
                region = ?, country = ?, category = ?, source = ?, source_url = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                business.name,
                normalize_name(business.name),
                business.website,
                business.domain,
                normalize_domain(business.domain or business.website),
                business.phone,
                normalize_phone(business.phone),
                phone_last10(business.phone),
                business.address,
                normalize_address(business.address),
                business.city,
                normalize_name(business.city),
                business.region,
                business.country,
                business.category,
                business.source,
                business.source_url,
                now,
                business.id,
            ),
        )
        self.connection.commit()
        updated = self.get_business(business.id)
        if updated is None:
            raise LookupError(f"business {business.id} not found")
        return updated

    def delete_business(self, business_id: int) -> bool:
        cursor = self.connection.execute("DELETE FROM businesses WHERE id = ?", (business_id,))
        self.connection.commit()
        return cursor.rowcount > 0

    # --- locations ------------------------------------------------------

    def add_locations(self, business_id: int, locations: list[Location]) -> None:
        self.connection.executemany(
            """
            INSERT INTO locations (
                business_id, name, address, city, region, country,
                latitude, longitude, source_url
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    business_id,
                    loc.name,
                    loc.address,
                    loc.city,
                    loc.region,
                    loc.country,
                    loc.latitude,
                    loc.longitude,
                    loc.source_url,
                )
                for loc in locations
            ],
        )
        self.connection.commit()

    def locations_for(self, business_id: int) -> list[Location]:
        rows = self.connection.execute(
            "SELECT * FROM locations WHERE business_id = ? ORDER BY id", (business_id,)
        ).fetchall()
        return [
            Location(
                id=int(row["id"]),
                business_id=int(row["business_id"]),
                name=row["name"],
                address=row["address"],
                city=row["city"],
                region=row["region"],
                country=row["country"],
                latitude=row["latitude"],
                longitude=row["longitude"],
                source_url=row["source_url"],
            )
            for row in rows
        ]

    def clear_locations(self, business_id: int) -> None:
        self.connection.execute("DELETE FROM locations WHERE business_id = ?", (business_id,))
        self.connection.commit()

    # --- sources --------------------------------------------------------

    def add_source(self, source: SourceRecord) -> SourceRecord:
        cursor = self.connection.execute(
            """
            INSERT INTO sources (
                business_id, source_type, source_url, provider, summary, retrieved_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                source.business_id,
                source.source_type,
                source.source_url,
                source.provider,
                source.summary,
                source.retrieved_at,
            ),
        )
        self.connection.commit()
        assert cursor.lastrowid is not None
        return SourceRecord(
            id=int(cursor.lastrowid),
            business_id=source.business_id,
            source_type=source.source_type,
            source_url=source.source_url,
            provider=source.provider,
            summary=source.summary,
            retrieved_at=source.retrieved_at,
        )

    def sources_for(self, business_id: int) -> list[SourceRecord]:
        rows = self.connection.execute(
            "SELECT * FROM sources WHERE business_id = ? ORDER BY id", (business_id,)
        ).fetchall()
        return [
            SourceRecord(
                id=int(row["id"]),
                business_id=int(row["business_id"]),
                source_type=row["source_type"],
                source_url=row["source_url"],
                provider=row["provider"],
                summary=row["summary"],
                retrieved_at=row["retrieved_at"],
            )
            for row in rows
        ]

    # --- signals --------------------------------------------------------

    def add_signal(self, signal: Signal) -> Signal:
        """Insert a signal; duplicate (business, key, source_url) is a no-op."""
        return self.add_signal_ex(signal)[0]

    def add_signal_ex(self, signal: Signal) -> tuple[Signal, bool]:
        """Insert a signal; returns (stored signal, True) if newly inserted."""
        cursor = self.connection.execute(
            """
            INSERT OR IGNORE INTO signals (
                business_id, source_id, category, key, value, evidence,
                confidence, source_url, source_type, observed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                signal.business_id,
                signal.source_id,
                str(signal.category),
                signal.key,
                signal.value,
                signal.evidence,
                str(signal.confidence),
                signal.source_url,
                signal.source_type,
                signal.observed_at,
            ),
        )
        self.connection.commit()
        inserted = cursor.rowcount > 0
        if not inserted:
            row = self.connection.execute(
                """
                SELECT * FROM signals
                WHERE business_id = ? AND key = ? AND source_url = ? LIMIT 1
                """,
                (signal.business_id, signal.key, signal.source_url),
            ).fetchone()
        else:
            assert cursor.lastrowid is not None
            row = self.connection.execute(
                "SELECT * FROM signals WHERE id = ?", (int(cursor.lastrowid),)
            ).fetchone()
        assert row is not None
        return _row_to_signal(row), inserted

    def add_metadata_signal_ex(self, signal: Signal) -> tuple[Signal, bool]:
        """Insert a discovery metadata signal, idempotent per (business, key).

        Metadata facts are business-level truths; their ``source_url`` is a
        fallback from the discovery record and may change between runs. Dedupe
        on the fact itself instead of ``(business_id, key, source_url)`` so a
        changed source URL cannot create a second row for the same fact, and
        preserve the first stored provenance (source_url, evidence, ...).

        Ordinary website-derived signals keep their existing
        ``(business_id, key, source_url)`` conflict semantics via
        :meth:`add_signal_ex`, so distinct source URLs remain distinct rows.
        """
        existing = self.connection.execute(
            """
            SELECT * FROM signals
            WHERE business_id = ? AND key = ? AND source_type = 'discovery'
            ORDER BY id LIMIT 1
            """,
            (signal.business_id, signal.key),
        ).fetchone()
        if existing is not None:
            return _row_to_signal(existing), False
        return self.add_signal_ex(signal)

    def signals_for(self, business_id: int) -> list[Signal]:
        rows = self.connection.execute(
            "SELECT * FROM signals WHERE business_id = ? ORDER BY id", (business_id,)
        ).fetchall()
        return [_row_to_signal(row) for row in rows]

    # --- lead scores ----------------------------------------------------

    def save_score(self, score: LeadScore) -> LeadScore:
        cursor = self.connection.execute(
            """
            INSERT INTO lead_scores (
                business_id, total, classification, fit, complexity, automation,
                buying, contributions_json, scored_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                score.business_id,
                score.total,
                str(score.classification),
                score.fit,
                score.complexity,
                score.automation,
                score.buying,
                json.dumps([_contribution_to_dict(c) for c in score.contributions]),
                score.scored_at or utc_now(),
            ),
        )
        self.connection.commit()
        assert cursor.lastrowid is not None
        saved = self.get_score(int(cursor.lastrowid))
        assert saved is not None
        return saved

    def get_score(self, score_id: int) -> LeadScore | None:
        row = self.connection.execute(
            "SELECT * FROM lead_scores WHERE id = ?", (score_id,)
        ).fetchone()
        return _row_to_score(row) if row else None

    def latest_score(self, business_id: int) -> LeadScore | None:
        row = self.connection.execute(
            "SELECT * FROM lead_scores WHERE business_id = ? ORDER BY id DESC LIMIT 1",
            (business_id,),
        ).fetchone()
        return _row_to_score(row) if row else None

    def latest_observed_at(self, business_id: int) -> str:
        """Most recent evidence timestamp (signals and sources) for a business."""
        row = self.connection.execute(
            """
            SELECT MAX(ts) FROM (
                SELECT MAX(observed_at) AS ts FROM signals WHERE business_id = ?
                UNION ALL
                SELECT MAX(retrieved_at) AS ts FROM sources WHERE business_id = ?
            )
            """,
            (business_id, business_id),
        ).fetchone()
        return str(row[0] or "")

    def is_score_stale(self, business_id: int) -> bool:
        """True when a stored score predates the newest recorded evidence."""
        score = self.latest_score(business_id)
        if score is None:
            return False
        latest = self.latest_observed_at(business_id)
        return bool(latest) and latest > score.scored_at

    # --- opportunities --------------------------------------------------

    def save_opportunity(self, opportunity: Opportunity) -> Opportunity:
        """Insert or replace the analysis of a given type for a business."""
        self.connection.execute(
            """
            INSERT OR REPLACE INTO opportunities (
                business_id, analysis_type, pain_points_json, opportunities_json,
                recommended_solution, recommended_package, package_price_usd,
                estimated_monthly_value_usd, confidence, reasoning,
                ungrounded_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                opportunity.business_id,
                str(opportunity.analysis_type),
                json.dumps(list(opportunity.pain_points)),
                json.dumps(list(opportunity.opportunities)),
                opportunity.recommended_solution,
                opportunity.recommended_package,
                opportunity.package_price_usd,
                opportunity.estimated_monthly_value_usd,
                str(opportunity.confidence),
                opportunity.reasoning,
                json.dumps(list(opportunity.ungrounded_claims)),
                opportunity.created_at or utc_now(),
            ),
        )
        self.connection.commit()
        assert opportunity.business_id is not None
        return (
            self.opportunity_for(opportunity.business_id, opportunity.analysis_type)
            or opportunity
        )

    def opportunity_for(
        self,
        business_id: int,
        analysis_type: AnalysisType | None = None,
    ) -> Opportunity | None:
        sql = "SELECT * FROM opportunities WHERE business_id = ?"
        params: list[Any] = [business_id]
        if analysis_type is not None:
            sql += " AND analysis_type = ?"
            params.append(str(analysis_type))
        sql += " ORDER BY id DESC LIMIT 1"
        row = self.connection.execute(sql, params).fetchone()
        return _row_to_opportunity(row) if row else None

    # --- research outcomes ----------------------------------------------

    def save_research_outcome(self, outcome: ResearchOutcome) -> ResearchOutcome:
        """Persist one research attempt, including failures and skips."""
        created_at = outcome.created_at or utc_now()
        cursor = self.connection.execute(
            """
            INSERT INTO research_outcomes (
                business_id, source_url, outcome, pages_fetched,
                signals_added, reason, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                outcome.business_id,
                outcome.source_url,
                outcome.outcome,
                outcome.pages_fetched,
                outcome.signals_added,
                outcome.reason,
                created_at,
            ),
        )
        self.connection.commit()
        assert cursor.lastrowid is not None
        return ResearchOutcome(
            id=int(cursor.lastrowid),
            business_id=outcome.business_id,
            source_url=outcome.source_url,
            outcome=outcome.outcome,
            pages_fetched=outcome.pages_fetched,
            signals_added=outcome.signals_added,
            reason=outcome.reason,
            created_at=created_at,
        )

    def research_outcomes_for(self, business_id: int) -> list[ResearchOutcome]:
        rows = self.connection.execute(
            "SELECT * FROM research_outcomes WHERE business_id = ? ORDER BY id",
            (business_id,),
        ).fetchall()
        return [_row_to_research_outcome(row) for row in rows]

    # --- contacts ---------------------------------------------------------

    def upsert_contact(self, contact: Contact) -> tuple[Contact, bool]:
        """Insert or refresh one contact without losing stronger evidence.

        Identity dedup (per business): an exact (name, email) match updates
        in place; a named person who previously had no address inherits it;
        the same normalized email under a different name row merges into the
        existing row. Stored status/confidence only ever strengthen, using
        ``UNKNOWN < INFERRED < VERIFIED`` with an authoritative ``INVALID``
        winning over everything, so a known-bad address is never masked by a
        later weaker observation. Returns ``(contact, inserted)``.
        """
        name_norm = normalize_name(contact.full_name)
        email_norm = contact.email_norm or contact.email.strip().lower()
        now = utc_now()
        existing_id = self._find_contact_id(contact.business_id, name_norm, email_norm)
        if existing_id is None:
            cursor = self.connection.execute(
                """
                INSERT INTO contacts (
                    business_id, full_name, name_norm, title, role_tier,
                    company_affiliation, email, email_norm, email_status,
                    confidence, provider, source_url, evidence, checked_at,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    contact.business_id,
                    contact.full_name,
                    name_norm,
                    contact.title,
                    contact.role_tier,
                    contact.company_affiliation,
                    contact.email,
                    email_norm,
                    str(contact.email_status),
                    str(contact.confidence),
                    contact.provider,
                    contact.source_url,
                    contact.evidence,
                    contact.checked_at or now,
                    now,
                    now,
                ),
            )
            self.connection.commit()
            assert cursor.lastrowid is not None
            created = self.get_contact(int(cursor.lastrowid))
            assert created is not None
            return created, True

        stored = self.get_contact(existing_id)
        assert stored is not None
        # Identity policy: the first non-empty name wins; identity details
        # (title/tier/affiliation) only come from a new row that itself
        # names the person, so a generic fallback row matched by email can
        # never blank out a named decision-maker.
        full_name = stored.full_name or contact.full_name
        named_new = bool(contact.full_name)
        title = (contact.title or stored.title) if named_new else stored.title
        role_tier = contact.role_tier if named_new else stored.role_tier
        affiliation = (
            contact.company_affiliation or stored.company_affiliation
            if named_new
            else stored.company_affiliation
        )
        improves = _EMAIL_STATUS_RANK[contact.email_status] >= _EMAIL_STATUS_RANK[
            stored.email_status
        ]
        if improves:
            self.connection.execute(
                """
                UPDATE contacts SET
                    full_name = ?, name_norm = ?, title = ?, role_tier = ?,
                    company_affiliation = ?, email = ?, email_norm = ?,
                    email_status = ?, confidence = ?, provider = ?,
                    source_url = ?, evidence = ?, checked_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    full_name,
                    normalize_name(full_name),
                    title,
                    role_tier,
                    affiliation,
                    contact.email,
                    email_norm,
                    str(contact.email_status),
                    str(contact.confidence),
                    contact.provider,
                    contact.source_url,
                    contact.evidence,
                    contact.checked_at or now,
                    now,
                    existing_id,
                ),
            )
        else:
            # Keep the stronger email/evidence; still record that we checked
            # again and refresh identity details from a named observation.
            self.connection.execute(
                """
                UPDATE contacts SET
                    title = ?, role_tier = ?, company_affiliation = ?,
                    checked_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    title,
                    role_tier,
                    affiliation,
                    contact.checked_at or now,
                    now,
                    existing_id,
                ),
            )
        self.connection.commit()
        refreshed = self.get_contact(existing_id)
        assert refreshed is not None
        return refreshed, False

    def _find_contact_id(
        self, business_id: int, name_norm: str, email_norm: str
    ) -> int | None:
        """Locate the existing row for this identity, if any."""
        if name_norm and email_norm:
            row = self.connection.execute(
                """
                SELECT id FROM contacts
                WHERE business_id = ? AND name_norm = ? AND email_norm = ?
                """,
                (business_id, name_norm, email_norm),
            ).fetchone()
            if row:
                return int(row["id"])
        if email_norm:
            # Same mailbox under any name (e.g. first seen as a generic
            # contact, later attributed to a person).
            row = self.connection.execute(
                "SELECT id FROM contacts WHERE business_id = ? AND email_norm = ?",
                (business_id, email_norm),
            ).fetchone()
            if row:
                return int(row["id"])
        if name_norm:
            # A person previously stored without any address inherits it.
            row = self.connection.execute(
                """
                SELECT id FROM contacts
                WHERE business_id = ? AND name_norm = ? AND email_norm = ''
                """,
                (business_id, name_norm),
            ).fetchone()
            if row:
                return int(row["id"])
        return None

    def get_contact(self, contact_id: int) -> Contact | None:
        row = self.connection.execute(
            "SELECT * FROM contacts WHERE id = ?", (contact_id,)
        ).fetchone()
        return _row_to_contact(row) if row else None

    def contacts_for(self, business_id: int) -> list[Contact]:
        rows = self.connection.execute(
            "SELECT * FROM contacts WHERE business_id = ? ORDER BY role_tier, id",
            (business_id,),
        ).fetchall()
        return [_row_to_contact(row) for row in rows]

    def contact_for_email(self, email_norm: str) -> Contact | None:
        """Find a stored contact by normalized address (any business)."""
        row = self.connection.execute(
            "SELECT * FROM contacts WHERE email_norm = ? ORDER BY id LIMIT 1",
            (email_norm.strip().lower(),),
        ).fetchone()
        return _row_to_contact(row) if row else None

    def record_contact_run(
        self, run: ContactDiscoveryRun
    ) -> ContactDiscoveryRun:
        """Persist one discovery attempt (including empty ones)."""
        checked_at = run.checked_at or utc_now()
        cursor = self.connection.execute(
            """
            INSERT INTO contact_discoveries (
                business_id, provider, reason, contacts_found,
                emails_found, checked_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                run.business_id,
                run.provider,
                run.reason,
                run.contacts_found,
                run.emails_found,
                checked_at,
            ),
        )
        self.connection.commit()
        assert cursor.lastrowid is not None
        return ContactDiscoveryRun(
            id=int(cursor.lastrowid),
            business_id=run.business_id,
            provider=run.provider,
            reason=run.reason,
            contacts_found=run.contacts_found,
            emails_found=run.emails_found,
            checked_at=checked_at,
        )

    def latest_contact_run(self, business_id: int) -> ContactDiscoveryRun | None:
        row = self.connection.execute(
            """
            SELECT * FROM contact_discoveries
            WHERE business_id = ? ORDER BY id DESC LIMIT 1
            """,
            (business_id,),
        ).fetchone()
        return _row_to_contact_run(row) if row else None


# --- row helpers ---------------------------------------------------------


def _row_to_business(row: sqlite3.Row) -> Business:
    return Business(
        id=int(row["id"]),
        name=row["name"],
        website=row["website"],
        domain=row["domain"],
        phone=row["phone"],
        address=row["address"],
        city=row["city"],
        region=row["region"],
        country=row["country"],
        category=row["category"],
        source=row["source"],
        source_url=row["source_url"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _row_to_signal(row: sqlite3.Row) -> Signal:
    return Signal(
        id=int(row["id"]),
        business_id=int(row["business_id"]),
        source_id=row["source_id"],
        category=SignalCategory(row["category"]),
        key=row["key"],
        value=row["value"],
        evidence=row["evidence"],
        confidence=Confidence(row["confidence"]),
        source_url=row["source_url"],
        source_type=row["source_type"],
        observed_at=row["observed_at"],
    )


def _contribution_to_dict(contribution: ScoreContribution) -> dict[str, Any]:
    return {
        "component": str(contribution.component),
        "key": contribution.key,
        "label": contribution.label,
        "points": contribution.points,
        "confidence": str(contribution.confidence),
        "evidence": contribution.evidence,
    }


def _row_to_score(row: sqlite3.Row) -> LeadScore:
    raw = json.loads(row["contributions_json"])
    contributions = tuple(
        ScoreContribution(
            component=item["component"],
            key=item["key"],
            label=item["label"],
            points=float(item["points"]),
            confidence=Confidence(item["confidence"]),
            evidence=item.get("evidence", ""),
        )
        for item in raw
    )
    return LeadScore(
        id=int(row["id"]),
        business_id=int(row["business_id"]),
        total=int(row["total"]),
        classification=Classification(row["classification"]),
        fit=int(row["fit"]),
        complexity=int(row["complexity"]),
        automation=int(row["automation"]),
        buying=int(row["buying"]),
        contributions=contributions,
        scored_at=row["scored_at"],
    )


def _row_to_opportunity(row: sqlite3.Row) -> Opportunity:
    return Opportunity(
        id=int(row["id"]),
        business_id=int(row["business_id"]),
        analysis_type=AnalysisType(row["analysis_type"]),
        pain_points=tuple(json.loads(row["pain_points_json"])),
        opportunities=tuple(json.loads(row["opportunities_json"])),
        recommended_solution=row["recommended_solution"],
        recommended_package=row["recommended_package"],
        package_price_usd=int(row["package_price_usd"]),
        estimated_monthly_value_usd=int(row["estimated_monthly_value_usd"]),
        confidence=Confidence(row["confidence"]),
        reasoning=row["reasoning"],
        ungrounded_claims=tuple(json.loads(row["ungrounded_json"])),
        created_at=row["created_at"],
    )


def _row_to_research_outcome(row: sqlite3.Row) -> ResearchOutcome:
    return ResearchOutcome(
        id=int(row["id"]),
        business_id=int(row["business_id"]),
        source_url=row["source_url"],
        outcome=row["outcome"],
        pages_fetched=int(row["pages_fetched"]),
        signals_added=int(row["signals_added"]),
        reason=row["reason"],
        created_at=row["created_at"],
    )


def _row_to_contact(row: sqlite3.Row) -> Contact:
    return Contact(
        id=int(row["id"]),
        business_id=int(row["business_id"]),
        full_name=row["full_name"],
        title=row["title"],
        role_tier=int(row["role_tier"]),
        company_affiliation=row["company_affiliation"],
        email=row["email"],
        email_norm=row["email_norm"],
        email_status=EmailStatus(row["email_status"]),
        confidence=Confidence(row["confidence"]),
        provider=row["provider"],
        source_url=row["source_url"],
        evidence=row["evidence"],
        checked_at=row["checked_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _row_to_contact_run(row: sqlite3.Row) -> ContactDiscoveryRun:
    return ContactDiscoveryRun(
        id=int(row["id"]),
        business_id=int(row["business_id"]),
        provider=row["provider"],
        reason=row["reason"],
        contacts_found=int(row["contacts_found"]),
        emails_found=int(row["emails_found"]),
        checked_at=row["checked_at"],
    )


__all__ = ["Repository", "utc_now"]
