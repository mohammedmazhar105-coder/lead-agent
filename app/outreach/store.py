"""All SQL access for the outreach subsystem.

Every statement is parameterized. The store owns no business logic: it reads
and writes campaigns, drafts, suppression entries, send attempts and the audit
trail, and converts rows to frozen dataclasses.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from typing import Any

from app.database.db import Database
from app.database.repository import utc_now
from app.models import Confidence
from app.outreach.compliance import normalize_email
from app.outreach.models import (
    AttendanceStatus,
    AuditEvent,
    Campaign,
    CampaignStatus,
    ConversionStatus,
    Draft,
    DraftOutcome,
    DraftStatus,
    MessagePurpose,
    PermissionBasis,
    PermissionRecord,
    PermissionStatus,
    SendAttempt,
    SendStatus,
    SuppressionEntry,
    Weakness,
)

# Statuses after which a draft is final: a recipient change must never reset the
# approval on a draft that has already been sent or reached a terminal outcome,
# so a send can never be replayed through the front door of a recipient edit.
_RECIPIENT_TERMINAL_STATUSES = (
    DraftStatus.SENT,
    DraftStatus.REPLIED,
    DraftStatus.BOUNCED,
    DraftStatus.SUPPRESSED,
)


class OutreachStore:
    def __init__(self, database: Database) -> None:
        self.db = database

    @property
    def connection(self) -> sqlite3.Connection:
        return self.db.connection

    # --- campaigns ------------------------------------------------------

    def create_campaign(self, campaign: Campaign) -> Campaign:
        now = utc_now()
        cursor = self.connection.execute(
            """
            INSERT INTO outreach_campaigns (
                name, goal, offer, status, sender_name, sender_email, reply_to,
                daily_limit, approved, approved_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                campaign.name,
                campaign.goal,
                campaign.offer,
                str(campaign.status),
                campaign.sender_name,
                campaign.sender_email,
                campaign.reply_to,
                campaign.daily_limit,
                1 if campaign.approved else 0,
                campaign.approved_at,
                now,
                now,
            ),
        )
        self.connection.commit()
        assert cursor.lastrowid is not None
        created = self.get_campaign(int(cursor.lastrowid))
        assert created is not None
        return created

    def get_campaign(self, campaign_id: int) -> Campaign | None:
        row = self.connection.execute(
            "SELECT * FROM outreach_campaigns WHERE id = ?", (campaign_id,)
        ).fetchone()
        return _row_to_campaign(row) if row else None

    def list_campaigns(self, limit: int = 100, offset: int = 0) -> list[Campaign]:
        rows = self.connection.execute(
            "SELECT * FROM outreach_campaigns ORDER BY id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        return [_row_to_campaign(row) for row in rows]

    def update_campaign_status(
        self, campaign_id: int, status: CampaignStatus
    ) -> Campaign | None:
        self.connection.execute(
            "UPDATE outreach_campaigns SET status = ?, updated_at = ? WHERE id = ?",
            (str(status), utc_now(), campaign_id),
        )
        self.connection.commit()
        return self.get_campaign(campaign_id)

    def approve_campaign(self, campaign_id: int) -> Campaign | None:
        now = utc_now()
        self.connection.execute(
            """
            UPDATE outreach_campaigns
            SET approved = 1, approved_at = ?, status = ?, updated_at = ?
            WHERE id = ?
            """,
            (now, str(CampaignStatus.ACTIVE), now, campaign_id),
        )
        self.connection.commit()
        return self.get_campaign(campaign_id)

    # --- drafts ---------------------------------------------------------

    def upsert_draft(self, draft: Draft) -> Draft:
        """Insert or update the draft for (campaign, business, step), keeping id.

        Regenerating never resurrects a terminal draft: a row already in
        ``SENT``/``REPLIED``/``BOUNCED``/``SUPPRESSED`` keeps that status even if
        its content is regenerated, so a send can never be replayed. The step is
        part of the identity: the initial draft is step ``0`` and each follow-up
        gets its own row.
        """
        now = utc_now()
        self.connection.execute(
            """
            INSERT INTO outreach_drafts (
                campaign_id, business_id, recipient_email, recipient_email_norm,
                recipient_source, subject, body, status, model, confidence,
                weakness_summary, evidence_json, validation_json, ungrounded_json,
                analysis_json, approved_content_hash,
                created_at, updated_at, approved_at, sent_at,
                edited_at, queued_at, replied_at, bounced_at,
                step, follow_up_of, due_at, purpose
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                      ?, ?, ?, ?, ?)
            ON CONFLICT(campaign_id, business_id, step) DO UPDATE SET
                recipient_email = excluded.recipient_email,
                recipient_email_norm = excluded.recipient_email_norm,
                recipient_source = excluded.recipient_source,
                subject = excluded.subject,
                body = excluded.body,
                status = CASE
                    WHEN outreach_drafts.status IN
                        ('SENT','REPLIED','BOUNCED','SUPPRESSED')
                    THEN outreach_drafts.status
                    ELSE excluded.status END,
                model = excluded.model,
                confidence = excluded.confidence,
                weakness_summary = excluded.weakness_summary,
                evidence_json = excluded.evidence_json,
                validation_json = excluded.validation_json,
                ungrounded_json = excluded.ungrounded_json,
                analysis_json = excluded.analysis_json,
                approved_content_hash = CASE
                    WHEN outreach_drafts.status IN
                        ('SENT','REPLIED','BOUNCED','SUPPRESSED')
                    THEN outreach_drafts.approved_content_hash
                    ELSE excluded.approved_content_hash END,
                updated_at = excluded.updated_at,
                approved_at = CASE
                    WHEN outreach_drafts.status IN
                        ('SENT','REPLIED','BOUNCED','SUPPRESSED')
                    THEN outreach_drafts.approved_at
                    ELSE excluded.approved_at END,
                sent_at = CASE
                    WHEN outreach_drafts.status IN
                        ('SENT','REPLIED','BOUNCED','SUPPRESSED')
                    THEN outreach_drafts.sent_at
                    ELSE excluded.sent_at END,
                edited_at = CASE
                    WHEN outreach_drafts.status IN
                        ('SENT','REPLIED','BOUNCED','SUPPRESSED')
                    THEN outreach_drafts.edited_at
                    ELSE excluded.edited_at END,
                queued_at = CASE
                    WHEN outreach_drafts.status IN
                        ('SENT','REPLIED','BOUNCED','SUPPRESSED')
                    THEN outreach_drafts.queued_at
                    ELSE excluded.queued_at END,
                replied_at = CASE
                    WHEN outreach_drafts.status IN
                        ('SENT','REPLIED','BOUNCED','SUPPRESSED')
                    THEN outreach_drafts.replied_at
                    ELSE excluded.replied_at END,
                bounced_at = CASE
                    WHEN outreach_drafts.status IN
                        ('SENT','REPLIED','BOUNCED','SUPPRESSED')
                    THEN outreach_drafts.bounced_at
                    ELSE excluded.bounced_at END,
                due_at = excluded.due_at,
                follow_up_of = excluded.follow_up_of,
                purpose = excluded.purpose
            """,
            (
                draft.campaign_id,
                draft.business_id,
                draft.recipient_email,
                normalize_email(draft.recipient_email),
                draft.recipient_source,
                draft.subject,
                draft.body,
                str(draft.status),
                draft.model,
                str(draft.confidence),
                draft.weakness_summary,
                json.dumps([_weakness_to_dict(w) for w in draft.evidence]),
                json.dumps(list(draft.validation)),
                json.dumps(list(draft.ungrounded_claims)),
                json.dumps(draft.analysis),
                draft.approved_content_hash,
                draft.created_at or now,
                now,
                draft.approved_at,
                draft.sent_at,
                draft.edited_at,
                draft.queued_at,
                draft.replied_at,
                draft.bounced_at,
                draft.step,
                draft.follow_up_of,
                draft.due_at,
                str(draft.purpose),
            ),
        )
        self.connection.commit()
        assert draft.campaign_id is not None and draft.business_id is not None
        found = self.draft_for(draft.campaign_id, draft.business_id, draft.step)
        assert found is not None
        return found

    def get_draft(self, draft_id: int) -> Draft | None:
        row = self.connection.execute(
            "SELECT * FROM outreach_drafts WHERE id = ?", (draft_id,)
        ).fetchone()
        return _row_to_draft(row) if row else None

    def draft_for(
        self, campaign_id: int, business_id: int, step: int = 0
    ) -> Draft | None:
        row = self.connection.execute(
            "SELECT * FROM outreach_drafts "
            "WHERE campaign_id = ? AND business_id = ? AND step = ?",
            (campaign_id, business_id, step),
        ).fetchone()
        return _row_to_draft(row) if row else None

    def list_drafts(
        self,
        *,
        campaign_id: int | None = None,
        status: DraftStatus | None = None,
        statuses: Sequence[DraftStatus] | None = None,
        step: int | None = None,
        follow_up_of: int | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[Draft]:
        sql = "SELECT * FROM outreach_drafts"
        clauses: list[str] = []
        params: list[Any] = []
        if campaign_id is not None:
            clauses.append("campaign_id = ?")
            params.append(campaign_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(str(status))
        elif statuses:
            placeholders = ", ".join("?" for _ in statuses)
            clauses.append(f"status IN ({placeholders})")
            params.extend(str(item) for item in statuses)
        if step is not None:
            clauses.append("step = ?")
            params.append(step)
        if follow_up_of is not None:
            clauses.append("follow_up_of = ?")
            params.append(follow_up_of)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        rows = self.connection.execute(sql, params).fetchall()
        return [_row_to_draft(row) for row in rows]

    def list_drafts_for_recipient(
        self,
        email: str,
        *,
        statuses: Sequence[DraftStatus] | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[Draft]:
        """Return drafts addressed to ``email`` (normalized comparison)."""
        sql = "SELECT * FROM outreach_drafts WHERE recipient_email_norm = ?"
        params: list[Any] = [normalize_email(email)]
        if statuses:
            placeholders = ", ".join("?" for _ in statuses)
            sql += f" AND status IN ({placeholders})"
            params.extend(str(item) for item in statuses)
        sql += " ORDER BY id LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        rows = self.connection.execute(sql, params).fetchall()
        return [_row_to_draft(row) for row in rows]

    def set_draft_status(
        self,
        draft_id: int,
        status: DraftStatus,
        *,
        approved_at: str = "",
        approved_content_hash: str = "",
        sent_at: str = "",
        queued_at: str = "",
        replied_at: str = "",
        bounced_at: str = "",
    ) -> Draft | None:
        now = utc_now()
        self.connection.execute(
            """
            UPDATE outreach_drafts
            SET status = ?, updated_at = ?,
                approved_at = CASE WHEN ? != '' THEN ? ELSE approved_at END,
                approved_content_hash = CASE WHEN ? != '' THEN ?
                    ELSE approved_content_hash END,
                sent_at = CASE WHEN ? != '' THEN ? ELSE sent_at END,
                queued_at = CASE WHEN ? != '' THEN ? ELSE queued_at END,
                replied_at = CASE WHEN ? != '' THEN ? ELSE replied_at END,
                bounced_at = CASE WHEN ? != '' THEN ? ELSE bounced_at END
            WHERE id = ?
            """,
            (
                str(status), now,
                approved_at, approved_at,
                approved_content_hash, approved_content_hash,
                sent_at, sent_at,
                queued_at, queued_at,
                replied_at, replied_at,
                bounced_at, bounced_at,
                draft_id,
            ),
        )
        self.connection.commit()
        return self.get_draft(draft_id)

    def update_draft_content(
        self,
        draft_id: int,
        *,
        subject: str,
        body: str,
        validation: Sequence[str],
        ungrounded: Sequence[str],
        edited_at: str,
    ) -> Draft | None:
        """Replace a draft's subject/body after an operator edit or regeneration.

        The edit resets the draft to ``DRAFT`` (clearing approval) so an edited
        message must be re-reviewed before it can be sent. Stored evidence is
        left untouched.
        """
        self.connection.execute(
            """
            UPDATE outreach_drafts
            SET subject = ?, body = ?, validation_json = ?, ungrounded_json = ?,
                status = ?, edited_at = ?, approved_at = '',
                approved_content_hash = '', updated_at = ?
            WHERE id = ?
            """,
            (
                subject,
                body,
                json.dumps(list(validation)),
                json.dumps(list(ungrounded)),
                str(DraftStatus.DRAFT),
                edited_at,
                utc_now(),
                draft_id,
            ),
        )
        self.connection.commit()
        return self.get_draft(draft_id)

    def queue_campaign(self, campaign_id: int) -> list[Draft]:
        """Move every APPROVED draft in a campaign to QUEUED for the next send."""
        now = utc_now()
        self.connection.execute(
            """
            UPDATE outreach_drafts
            SET status = ?, queued_at = ?, updated_at = ?
            WHERE campaign_id = ? AND status = ?
            """,
            (str(DraftStatus.QUEUED), now, now, campaign_id, str(DraftStatus.APPROVED)),
        )
        self.connection.commit()
        return self.list_drafts(campaign_id=campaign_id, status=DraftStatus.QUEUED)

    def has_sent_attempt(self, draft_id: int) -> bool:
        row = self.connection.execute(
            "SELECT 1 FROM outreach_send_attempts WHERE draft_id = ? AND status = 'SENT' "
            "LIMIT 1",
            (draft_id,),
        ).fetchone()
        return row is not None

    def update_draft_recipient(
        self, draft_id: int, email: str, source: str = ""
    ) -> Draft | None:
        """Replace a draft's recipient after an operator supplies an address.

        Changing the recipient invalidates any prior approval: approval is bound
        to the exact recipient, subject and body, so a new address must be
        re-reviewed before it can be sent. Terminal drafts (already sent or with
        a final outcome) keep their status and approval so a send is never
        replayed; only a non-terminal draft is reset to ``DRAFT``.
        """
        # Only reset approval when the address actually changes; re-importing
        # the same address must not silently drop a valid approval.
        current = self.get_draft(draft_id)
        if current is None:
            return None
        unchanged = normalize_email(current.recipient_email) == normalize_email(email)
        if unchanged:
            return current
        reset = current.status not in _RECIPIENT_TERMINAL_STATUSES
        self.connection.execute(
            """
            UPDATE outreach_drafts
            SET recipient_email = ?, recipient_email_norm = ?, recipient_source = ?,
                status = CASE WHEN ? THEN ? ELSE status END,
                approved_at = CASE WHEN ? THEN '' ELSE approved_at END,
                approved_content_hash = CASE WHEN ? THEN ''
                    ELSE approved_content_hash END,
                updated_at = ?
            WHERE id = ?
            """,
            (
                email,
                normalize_email(email),
                source,
                1 if reset else 0,
                str(DraftStatus.DRAFT),
                1 if reset else 0,
                1 if reset else 0,
                utc_now(),
                draft_id,
            ),
        )
        self.connection.commit()
        return self.get_draft(draft_id)

    # --- suppression ----------------------------------------------------

    def add_suppression(
        self, email: str, *, reason: str = "", note: str = ""
    ) -> SuppressionEntry:
        now = utc_now()
        norm = normalize_email(email)
        self.connection.execute(
            """
            INSERT INTO outreach_suppression (email_norm, reason, note, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(email_norm) DO UPDATE SET
                reason = excluded.reason, note = excluded.note
            """,
            (norm, reason, note, now),
        )
        self.connection.commit()
        row = self.connection.execute(
            "SELECT * FROM outreach_suppression WHERE email_norm = ?", (norm,)
        ).fetchone()
        assert row is not None
        return _row_to_suppression(row)

    def is_suppressed(self, email: str) -> bool:
        row = self.connection.execute(
            "SELECT 1 FROM outreach_suppression WHERE email_norm = ? LIMIT 1",
            (normalize_email(email),),
        ).fetchone()
        return row is not None

    def remove_suppression(self, email: str) -> bool:
        cursor = self.connection.execute(
            "DELETE FROM outreach_suppression WHERE email_norm = ?",
            (normalize_email(email),),
        )
        self.connection.commit()
        return cursor.rowcount > 0

    def list_suppression(self, limit: int = 500, offset: int = 0) -> list[SuppressionEntry]:
        rows = self.connection.execute(
            "SELECT * FROM outreach_suppression ORDER BY id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        return [_row_to_suppression(row) for row in rows]

    # --- permissions ----------------------------------------------------

    def record_permission(self, record: PermissionRecord) -> PermissionRecord:
        """Insert or update the permission for (email, purpose).

        Re-recording is treated as re-consent: it reactivates a withdrawn record
        and clears ``withdrawn_at``. The original ``created_at`` is preserved so
        the first time consent was captured is never lost.
        """
        now = utc_now()
        norm = normalize_email(record.email)
        self.connection.execute(
            """
            INSERT INTO outreach_permissions (
                email_norm, purpose, basis, evidence, evidence_source, recorded_by,
                status, created_at, updated_at, withdrawn_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(email_norm, purpose) DO UPDATE SET
                basis = excluded.basis,
                evidence = excluded.evidence,
                evidence_source = excluded.evidence_source,
                recorded_by = excluded.recorded_by,
                status = excluded.status,
                updated_at = excluded.updated_at,
                withdrawn_at = excluded.withdrawn_at
            """,
            (
                norm,
                str(record.purpose),
                str(record.basis),
                record.evidence,
                record.evidence_source,
                record.recorded_by,
                str(record.status),
                record.created_at or now,
                now,
                record.withdrawn_at,
            ),
        )
        self.connection.commit()
        found = self.get_permission(norm, record.purpose)
        assert found is not None
        return found

    def get_permission(
        self, email: str, purpose: MessagePurpose = MessagePurpose.MARKETING
    ) -> PermissionRecord | None:
        row = self.connection.execute(
            "SELECT * FROM outreach_permissions WHERE email_norm = ? AND purpose = ?",
            (normalize_email(email), str(purpose)),
        ).fetchone()
        return _row_to_permission(row) if row else None

    def get_active_permission(
        self, email: str, purpose: MessagePurpose = MessagePurpose.MARKETING
    ) -> PermissionRecord | None:
        """Return the ACTIVE permission for (email, purpose), or ``None``."""
        row = self.connection.execute(
            "SELECT * FROM outreach_permissions "
            "WHERE email_norm = ? AND purpose = ? AND status = 'ACTIVE'",
            (normalize_email(email), str(purpose)),
        ).fetchone()
        return _row_to_permission(row) if row else None

    def withdraw_permission(
        self, email: str, purpose: MessagePurpose = MessagePurpose.MARKETING
    ) -> PermissionRecord | None:
        """Mark a permission WITHDRAWN (kept for audit), or ``None`` if absent."""
        now = utc_now()
        cursor = self.connection.execute(
            """
            UPDATE outreach_permissions
            SET status = ?, withdrawn_at = ?, updated_at = ?
            WHERE email_norm = ? AND purpose = ?
            """,
            (str(PermissionStatus.WITHDRAWN), now, now, normalize_email(email), str(purpose)),
        )
        self.connection.commit()
        if cursor.rowcount == 0:
            return None
        return self.get_permission(email, purpose)

    def list_permissions(self, limit: int = 500, offset: int = 0) -> list[PermissionRecord]:
        rows = self.connection.execute(
            "SELECT * FROM outreach_permissions ORDER BY id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        return [_row_to_permission(row) for row in rows]

    # --- outcomes -------------------------------------------------------
    #
    # One row per draft. The store only persists what the service validates:
    # booking before attendance before conversion, and nothing for a draft that
    # was never sent. Nothing here is ever created by the send path.

    def get_outcome(self, draft_id: int) -> DraftOutcome | None:
        row = self.connection.execute(
            "SELECT * FROM outreach_outcomes WHERE draft_id = ?", (draft_id,)
        ).fetchone()
        return _row_to_outcome(row) if row else None

    def upsert_outcome(self, outcome: DraftOutcome) -> DraftOutcome:
        now = utc_now()
        assert outcome.draft_id is not None
        self.connection.execute(
            """
            INSERT INTO outreach_outcomes (
                draft_id, campaign_id, business_id,
                booked_at, booking_evidence, booking_source,
                attendance, attended_at, conversion, converted_at,
                notes, recorded_by, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(draft_id) DO UPDATE SET
                booked_at = excluded.booked_at,
                booking_evidence = excluded.booking_evidence,
                booking_source = excluded.booking_source,
                attendance = excluded.attendance,
                attended_at = excluded.attended_at,
                conversion = excluded.conversion,
                converted_at = excluded.converted_at,
                notes = excluded.notes,
                recorded_by = excluded.recorded_by,
                updated_at = excluded.updated_at
            """,
            (
                outcome.draft_id,
                outcome.campaign_id,
                outcome.business_id,
                outcome.booked_at,
                outcome.booking_evidence,
                outcome.booking_source,
                str(outcome.attendance),
                outcome.attended_at,
                str(outcome.conversion),
                outcome.converted_at,
                outcome.notes,
                outcome.recorded_by,
                outcome.created_at or now,
                now,
            ),
        )
        self.connection.commit()
        saved = self.get_outcome(outcome.draft_id)
        assert saved is not None
        return saved

    def list_outcomes(
        self,
        *,
        campaign_id: int | None = None,
        business_id: int | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> list[DraftOutcome]:
        clauses: list[str] = []
        params: list[object] = []
        if campaign_id is not None:
            clauses.append("campaign_id = ?")
            params.append(campaign_id)
        if business_id is not None:
            clauses.append("business_id = ?")
            params.append(business_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.extend([limit, offset])
        rows = self.connection.execute(
            f"SELECT * FROM outreach_outcomes {where} ORDER BY id DESC "
            "LIMIT ? OFFSET ?",
            params,
        ).fetchall()
        return [_row_to_outcome(row) for row in rows]

    # --- send attempts --------------------------------------------------

    def add_send_attempt(self, attempt: SendAttempt) -> SendAttempt:
        now = utc_now()
        cursor = self.connection.execute(
            """
            INSERT INTO outreach_send_attempts (
                draft_id, campaign_id, provider, status, message_id, error, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                attempt.draft_id,
                attempt.campaign_id,
                attempt.provider,
                str(attempt.status),
                attempt.message_id,
                attempt.error,
                attempt.created_at or now,
            ),
        )
        self.connection.commit()
        assert cursor.lastrowid is not None
        row = self.connection.execute(
            "SELECT * FROM outreach_send_attempts WHERE id = ?", (int(cursor.lastrowid),)
        ).fetchone()
        assert row is not None
        return _row_to_attempt(row)

    def attempts_for_draft(self, draft_id: int) -> list[SendAttempt]:
        rows = self.connection.execute(
            "SELECT * FROM outreach_send_attempts WHERE draft_id = ? ORDER BY id",
            (draft_id,),
        ).fetchall()
        return [_row_to_attempt(row) for row in rows]

    def count_sent_on(self, campaign_id: int, date_prefix: str) -> int:
        row = self.connection.execute(
            """
            SELECT COUNT(*) FROM outreach_send_attempts
            WHERE campaign_id = ? AND status = 'SENT' AND created_at LIKE ?
            """,
            (campaign_id, f"{date_prefix}%"),
        ).fetchone()
        return int(row[0]) if row else 0

    def count_sent_hour(self, campaign_id: int, hour_prefix: str) -> int:
        """Count SENT attempts whose timestamp starts with ``hour_prefix``.

        ``hour_prefix`` is an ISO timestamp truncated to the hour, e.g.
        ``2026-10-14T12``. Used to enforce the optional per-hour send cap.
        """
        row = self.connection.execute(
            """
            SELECT COUNT(*) FROM outreach_send_attempts
            WHERE campaign_id = ? AND status = 'SENT' AND created_at LIKE ?
            """,
            (campaign_id, f"{hour_prefix}%"),
        ).fetchone()
        return int(row[0]) if row else 0

    # --- audit ----------------------------------------------------------

    def record_audit(
        self,
        event_type: str,
        *,
        entity_type: str = "",
        entity_id: int | None = None,
        detail: dict[str, Any] | None = None,
    ) -> AuditEvent:
        now = utc_now()
        cursor = self.connection.execute(
            """
            INSERT INTO outreach_audit (
                event_type, entity_type, entity_id, detail_json, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (event_type, entity_type, entity_id, json.dumps(detail or {}), now),
        )
        self.connection.commit()
        assert cursor.lastrowid is not None
        return AuditEvent(
            id=int(cursor.lastrowid),
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            detail=detail or {},
            created_at=now,
        )

    def list_audit(self, limit: int = 200, offset: int = 0) -> list[AuditEvent]:
        rows = self.connection.execute(
            "SELECT * FROM outreach_audit ORDER BY id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        return [_row_to_audit(row) for row in rows]


# --- row helpers -------------------------------------------------------


def _row_to_campaign(row: sqlite3.Row) -> Campaign:
    return Campaign(
        id=int(row["id"]),
        name=row["name"],
        goal=row["goal"],
        offer=row["offer"],
        status=CampaignStatus(row["status"]),
        sender_name=row["sender_name"],
        sender_email=row["sender_email"],
        reply_to=row["reply_to"],
        daily_limit=int(row["daily_limit"]),
        approved=bool(row["approved"]),
        approved_at=row["approved_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _row_to_draft(row: sqlite3.Row) -> Draft:
    raw_evidence = json.loads(row["evidence_json"] or "[]")
    evidence = tuple(_weakness_from_dict(item) for item in raw_evidence)
    return Draft(
        id=int(row["id"]),
        campaign_id=int(row["campaign_id"]),
        business_id=int(row["business_id"]),
        recipient_email=row["recipient_email"],
        recipient_source=row["recipient_source"],
        subject=row["subject"],
        body=row["body"],
        status=DraftStatus(row["status"]),
        model=row["model"],
        confidence=Confidence(row["confidence"]),
        weakness_summary=row["weakness_summary"],
        evidence=evidence,
        validation=tuple(json.loads(row["validation_json"] or "[]")),
        ungrounded_claims=tuple(json.loads(row["ungrounded_json"] or "[]")),
        analysis=dict(json.loads(row["analysis_json"] or "{}")),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        approved_at=row["approved_at"],
        approved_content_hash=row["approved_content_hash"],
        sent_at=row["sent_at"],
        edited_at=row["edited_at"],
        queued_at=row["queued_at"],
        replied_at=row["replied_at"],
        bounced_at=row["bounced_at"],
        step=int(row["step"]),
        due_at=row["due_at"],
        follow_up_of=(
            int(row["follow_up_of"]) if row["follow_up_of"] is not None else None
        ),
        purpose=MessagePurpose(row["purpose"]),
    )


def _row_to_suppression(row: sqlite3.Row) -> SuppressionEntry:
    return SuppressionEntry(
        id=int(row["id"]),
        email=row["email_norm"],
        reason=row["reason"],
        note=row["note"],
        created_at=row["created_at"],
    )


def _row_to_permission(row: sqlite3.Row) -> PermissionRecord:
    return PermissionRecord(
        id=int(row["id"]),
        email=row["email_norm"],
        purpose=MessagePurpose(row["purpose"]),
        basis=PermissionBasis(row["basis"]),
        evidence=row["evidence"],
        evidence_source=row["evidence_source"],
        recorded_by=row["recorded_by"],
        status=PermissionStatus(row["status"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        withdrawn_at=row["withdrawn_at"],
    )


def _row_to_outcome(row: sqlite3.Row) -> DraftOutcome:
    return DraftOutcome(
        id=int(row["id"]),
        draft_id=int(row["draft_id"]),
        campaign_id=int(row["campaign_id"]),
        business_id=int(row["business_id"]),
        booked_at=row["booked_at"],
        booking_evidence=row["booking_evidence"],
        booking_source=row["booking_source"],
        attendance=AttendanceStatus(row["attendance"]),
        attended_at=row["attended_at"],
        conversion=ConversionStatus(row["conversion"]),
        converted_at=row["converted_at"],
        notes=row["notes"],
        recorded_by=row["recorded_by"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _row_to_attempt(row: sqlite3.Row) -> SendAttempt:
    return SendAttempt(
        id=int(row["id"]),
        draft_id=int(row["draft_id"]),
        campaign_id=int(row["campaign_id"]),
        provider=row["provider"],
        status=SendStatus(row["status"]),
        message_id=row["message_id"],
        error=row["error"],
        created_at=row["created_at"],
    )


def _row_to_audit(row: sqlite3.Row) -> AuditEvent:
    return AuditEvent(
        id=int(row["id"]),
        event_type=row["event_type"],
        entity_type=row["entity_type"],
        entity_id=row["entity_id"],
        detail=json.loads(row["detail_json"] or "{}"),
        created_at=row["created_at"],
    )


def _weakness_to_dict(weakness: Weakness) -> dict[str, Any]:
    return {
        "key": weakness.key,
        "label": weakness.label,
        "detail": weakness.detail,
        "severity": weakness.severity,
        "confidence": str(weakness.confidence),
        "evidence": weakness.evidence,
        "source_url": weakness.source_url,
    }


def _weakness_from_dict(data: dict[str, Any]) -> Weakness:
    return Weakness(
        key=str(data.get("key", "")),
        label=str(data.get("label", "")),
        detail=str(data.get("detail", "")),
        severity=str(data.get("severity", "medium")),
        confidence=Confidence(data.get("confidence", "UNKNOWN")),
        evidence=str(data.get("evidence", "")),
        source_url=str(data.get("source_url", "")),
    )


__all__ = ["OutreachStore"]
