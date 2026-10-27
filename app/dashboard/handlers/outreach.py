"""Outreach endpoints: campaigns, drafts, approval, suppression and send.

Sending goes through :mod:`app.outreach.service`, which refuses to send unless
sending is enabled, the campaign is approved and every safety gate passes. The
default provider is offline, so these endpoints never touch the network in
tests or default deployments.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.config.defaults import load_outreach
from app.dashboard.http import Request, Response
from app.dashboard.json_utils import to_jsonable
from app.dashboard.router import Handler
from app.opportunities.ai import AiCallBudget
from app.outreach import service
from app.outreach.compliance import is_valid_email
from app.outreach.followups import followup_settings
from app.outreach.models import CampaignStatus, Draft
from app.outreach.store import OutreachStore
from app.sales import service as sales_service

if TYPE_CHECKING:
    from app.dashboard.app import DashboardApp
    from app.dashboard.router import Router


def _json_object(request: Request) -> dict[str, Any] | Response:
    try:
        payload = request.json()
    except ValueError:
        return Response.error(400, "invalid JSON body")
    if not isinstance(payload, dict):
        return Response.error(400, "request body must be a JSON object")
    return payload


def _path_id(request: Request) -> int:
    try:
        return int(request.param("id"))
    except (TypeError, ValueError):
        return -1


def _int_ids(raw: Any) -> list[int]:
    if not isinstance(raw, list):
        return []
    ids: list[int] = []
    for item in raw:
        try:
            ids.append(int(item))
        except (TypeError, ValueError):
            continue
    return ids


def _recipients(raw: Any) -> dict[int, str]:
    if not isinstance(raw, dict):
        return {}
    mapping: dict[int, str] = {}
    for key, value in raw.items():
        try:
            mapping[int(key)] = str(value).strip()
        except (TypeError, ValueError):
            continue
    return mapping


def _business_name(repository: Any, business_id: int | None) -> str:
    if business_id is None:
        return "Business #?"
    business = repository.get_business(business_id)
    return business.name if business is not None else f"Business #{business_id}"


def _draft_payload(
    settings: Any,
    draft: Draft,
    *,
    business_name: str = "",
    outcome: Any = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = dict(to_jsonable(draft))
    payload["business_name"] = business_name or f"Business #{draft.business_id}"
    # The payload already carries the full subject/body and the exact-version
    # ``approved_content_hash``; the outcome block adds the manual meeting trail
    # (or ``None`` when nothing has been recorded).
    payload["outcome"] = (
        None
        if outcome is None
        else {**to_jsonable(outcome), "stage": outcome.stage, "booked": outcome.booked}
    )
    payload["preview"] = None
    if draft.recipient_email and is_valid_email(draft.recipient_email):
        message, problems = service.compose_outgoing(settings, draft)
        payload["preview"] = {
            "subject": message.subject,
            "body": message.body,
            "to_email": message.to_email,
            "problems": problems,
        }
    return payload


def outreach_config(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        settings = app.engine_settings
        followups = followup_settings(load_outreach(settings.outreach_file or None))
        return Response.json(
            {
                "sending_enabled": settings.outreach_sending_enabled,
                "provider": settings.outreach_provider,
                "sender_name": settings.outreach_sender_name,
                "sender_email": settings.outreach_sender_email,
                "daily_limit": settings.outreach_daily_limit,
                "hourly_limit": settings.outreach_hourly_limit,
                "quiet_hours": {
                    "start": settings.outreach_quiet_hours_start,
                    "end": settings.outreach_quiet_hours_end,
                    "timezone": settings.outreach_timezone,
                },
                "min_send_interval_seconds": settings.outreach_min_send_interval_seconds,
                "send_max_retries": settings.outreach_send_max_retries,
                "physical_address_configured": bool(settings.outreach_physical_address),
                "unsubscribe_configured": bool(
                    settings.outreach_unsubscribe_base_url
                    and settings.outreach_unsubscribe_secret
                ),
                "ai_enabled": settings.ai_enabled,
                "followups": {
                    "enabled": followups["enabled"],
                    "delay_days": followups["delay_days"],
                    "max_steps": followups["max_steps"],
                },
                "require_permission": settings.outreach_require_permission,
            }
        )

    return handler


def list_campaigns(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            campaigns = store.list_campaigns()
            payload = [
                {**dict(to_jsonable(c)), "draft_count": len(store.list_drafts(campaign_id=c.id))}
                for c in campaigns
            ]
        return Response.json({"campaigns": payload})

    return handler


def create_campaign(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        payload = _json_object(request)
        if isinstance(payload, Response):
            return payload
        name = str(payload.get("name", "")).strip()
        if not name:
            return Response.error(400, "name is required")
        try:
            daily_limit = int(payload.get("daily_limit", 0))
        except (TypeError, ValueError):
            return Response.error(400, "daily_limit must be an integer")
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            campaign = service.create_campaign(
                store,
                name=name,
                goal=str(payload.get("goal", "")),
                offer=str(payload.get("offer", "")),
                sender_name=str(payload.get("sender_name", "")),
                sender_email=str(payload.get("sender_email", "")),
                reply_to=str(payload.get("reply_to", "")),
                daily_limit=daily_limit,
            )
        return Response.json(campaign, status=201)

    return handler


def campaign_detail(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        campaign_id = _path_id(request)
        if campaign_id < 0:
            return Response.error(400, "invalid campaign id")
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            campaign = store.get_campaign(campaign_id)
            if campaign is None:
                return Response.error(404, "campaign not found")
            drafts = store.list_drafts(campaign_id=campaign_id)
            outcomes = {
                outcome.draft_id: outcome
                for outcome in store.list_outcomes(campaign_id=campaign_id)
            }
            payload = {
                **dict(to_jsonable(campaign)),
                "drafts": [
                    _draft_payload(
                        app.engine_settings,
                        d,
                        business_name=_business_name(repository, d.business_id),
                        outcome=outcomes.get(d.id),
                    )
                    for d in drafts
                ],
            }
        return Response.json(payload)

    return handler


def approve_campaign(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        campaign_id = _path_id(request)
        if campaign_id < 0:
            return Response.error(400, "invalid campaign id")
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            try:
                campaign = service.approve_campaign(store, campaign_id)
            except LookupError:
                return Response.error(404, "campaign not found")
        return Response.json(campaign)

    return handler


def generate_drafts(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        campaign_id = _path_id(request)
        if campaign_id < 0:
            return Response.error(400, "invalid campaign id")
        payload = _json_object(request)
        if isinstance(payload, Response):
            return payload
        business_ids = _int_ids(payload.get("business_ids"))
        if not business_ids:
            return Response.error(400, "business_ids must be a non-empty list")
        recipients = _recipients(payload.get("recipients"))
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            if store.get_campaign(campaign_id) is None:
                return Response.error(404, "campaign not found")
            drafts = service.generate_drafts(
                store,
                repository,
                app.engine_settings,
                campaign_id,
                business_ids,
                recipients=recipients,
            )
            payload_out = [
                _draft_payload(
                    app.engine_settings,
                    d,
                    business_name=_business_name(repository, d.business_id),
                )
                for d in drafts
            ]
        return Response.json({"drafts": payload_out})

    return handler


def generate_sales_drafts(app: DashboardApp) -> Handler:
    """Generate grounded sales-engine drafts (evidence + psychology) for a campaign.

    Separate from the plain ``generate_drafts`` endpoint: this runs the
    ``app.sales`` path, which builds an evidence-grounded brief, selects
    psychology principles conservatively and records the analysis with the draft.
    It never sends anything.
    """
    def handler(request: Request) -> Response:
        campaign_id = _path_id(request)
        if campaign_id < 0:
            return Response.error(400, "invalid campaign id")
        payload = _json_object(request)
        if isinstance(payload, Response):
            return payload
        business_ids = _int_ids(payload.get("business_ids"))
        if not business_ids:
            return Response.error(400, "business_ids must be a non-empty list")
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            if store.get_campaign(campaign_id) is None:
                return Response.error(404, "campaign not found")
            try:
                results = sales_service.generate_sales_drafts(
                    store,
                    repository,
                    app.engine_settings,
                    campaign_id,
                    business_ids,
                    budget=AiCallBudget(app.engine_settings.ai_max_calls),
                )
            except ValueError as exc:
                return Response.error(409, str(exc))
            out = [
                _draft_payload(
                    app.engine_settings,
                    r.draft,
                    business_name=_business_name(repository, r.draft.business_id),
                )
                for r in results
            ]
        return Response.json({"drafts": out})

    return handler


def draft_detail(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        draft_id = _path_id(request)
        if draft_id < 0:
            return Response.error(400, "invalid draft id")
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            draft = store.get_draft(draft_id)
            if draft is None:
                return Response.error(404, "draft not found")
            payload = _draft_payload(
                app.engine_settings,
                draft,
                business_name=_business_name(repository, draft.business_id),
                outcome=store.get_outcome(draft_id),
            )
        return Response.json(payload)

    return handler


def set_recipient(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        draft_id = _path_id(request)
        if draft_id < 0:
            return Response.error(400, "invalid draft id")
        payload = _json_object(request)
        if isinstance(payload, Response):
            return payload
        email = str(payload.get("email", "")).strip()
        source = str(payload.get("source", "manual")).strip() or "manual"
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            try:
                draft = service.import_recipient(
                    store, draft_id, email, source=source, repository=repository
                )
            except ValueError as exc:
                return Response.error(400, str(exc))
            except LookupError:
                return Response.error(404, "draft not found")
        return Response.json(draft)

    return handler


def approve_draft(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        draft_id = _path_id(request)
        if draft_id < 0:
            return Response.error(400, "invalid draft id")
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            try:
                draft = service.approve_draft(store, app.engine_settings, draft_id)
            except ValueError as exc:
                return Response.error(409, str(exc))
            except LookupError:
                return Response.error(404, "draft not found")
        return Response.json(draft)

    return handler


def reject_draft(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        draft_id = _path_id(request)
        if draft_id < 0:
            return Response.error(400, "invalid draft id")
        reason = ""
        payload = _json_object(request)
        if isinstance(payload, dict):
            reason = str(payload.get("reason", ""))
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            try:
                draft = service.reject_draft(store, draft_id, reason=reason)
            except LookupError:
                return Response.error(404, "draft not found")
        return Response.json(draft)

    return handler


def edit_draft(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        draft_id = _path_id(request)
        if draft_id < 0:
            return Response.error(400, "invalid draft id")
        payload = _json_object(request)
        if isinstance(payload, Response):
            return payload
        subject = str(payload.get("subject", ""))
        body = str(payload.get("body", ""))
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            try:
                draft = service.edit_draft(
                    store,
                    repository,
                    app.engine_settings,
                    draft_id,
                    subject=subject,
                    body=body,
                )
            except ValueError as exc:
                return Response.error(409, str(exc))
            except LookupError:
                return Response.error(404, "draft not found")
            out = _draft_payload(
                app.engine_settings,
                draft,
                business_name=_business_name(repository, draft.business_id),
            )
        return Response.json(out)

    return handler


def regenerate_draft(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        draft_id = _path_id(request)
        if draft_id < 0:
            return Response.error(400, "invalid draft id")
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            try:
                draft = service.regenerate_draft(
                    store, repository, app.engine_settings, draft_id
                )
            except ValueError as exc:
                return Response.error(409, str(exc))
            except LookupError:
                return Response.error(404, "draft not found")
            out = _draft_payload(
                app.engine_settings,
                draft,
                business_name=_business_name(repository, draft.business_id),
            )
        return Response.json(out)

    return handler


def bulk_review(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        payload = _json_object(request)
        if isinstance(payload, Response):
            return payload
        action = str(payload.get("action", "")).strip()
        draft_ids = _int_ids(payload.get("draft_ids"))
        if action not in ("approve", "reject"):
            return Response.error(400, "action must be 'approve' or 'reject'")
        if not draft_ids:
            return Response.error(400, "draft_ids must be a non-empty list")
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            try:
                results = service.bulk_review(
                    store, app.engine_settings, draft_ids, action=action
                )
            except ValueError as exc:
                return Response.error(400, str(exc))
        return Response.json({"action": action, "results": results})

    return handler


def mark_draft_replied(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        draft_id = _path_id(request)
        if draft_id < 0:
            return Response.error(400, "invalid draft id")
        payload = _json_object(request)
        note = str(payload.get("note", "")) if isinstance(payload, dict) else ""
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            try:
                draft = service.mark_replied(store, draft_id, note=note)
            except ValueError as exc:
                return Response.error(409, str(exc))
            except LookupError:
                return Response.error(404, "draft not found")
        return Response.json(draft)

    return handler


def mark_draft_bounced(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        draft_id = _path_id(request)
        if draft_id < 0:
            return Response.error(400, "invalid draft id")
        payload = _json_object(request)
        note = str(payload.get("note", "")) if isinstance(payload, dict) else ""
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            try:
                draft = service.mark_bounced(store, draft_id, note=note)
            except ValueError as exc:
                return Response.error(409, str(exc))
            except LookupError:
                return Response.error(404, "draft not found")
        return Response.json(draft)

    return handler


def queue_campaign(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        campaign_id = _path_id(request)
        if campaign_id < 0:
            return Response.error(400, "invalid campaign id")
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            try:
                queued = service.queue_campaign(store, campaign_id)
            except ValueError as exc:
                return Response.error(409, str(exc))
            except LookupError:
                return Response.error(404, "campaign not found")
        return Response.json({"queued": len(queued)})

    return handler


def schedule_followup(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        draft_id = _path_id(request)
        if draft_id < 0:
            return Response.error(400, "invalid draft id")
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            try:
                draft = service.schedule_followup(
                    store, repository, app.engine_settings, draft_id
                )
            except ValueError as exc:
                return Response.error(409, str(exc))
            except LookupError:
                return Response.error(404, "draft not found")
            if draft is None:
                return Response.json({"scheduled": False, "draft": None})
            out = _draft_payload(
                app.engine_settings,
                draft,
                business_name=_business_name(repository, draft.business_id),
            )
        return Response.json({"scheduled": True, "draft": out}, status=201)

    return handler


def schedule_campaign_followups(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        campaign_id = _path_id(request)
        if campaign_id < 0:
            return Response.error(400, "invalid campaign id")
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            try:
                drafts = service.schedule_followups_for_campaign(
                    store, repository, app.engine_settings, campaign_id
                )
            except LookupError:
                return Response.error(404, "campaign not found")
            payload = [
                _draft_payload(
                    app.engine_settings,
                    d,
                    business_name=_business_name(repository, d.business_id),
                )
                for d in drafts
            ]
        return Response.json({"drafts": payload})

    return handler


def cancel_followups(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        draft_id = _path_id(request)
        if draft_id < 0:
            return Response.error(400, "invalid draft id")
        payload = _json_object(request)
        reason = str(payload.get("reason", "")) if isinstance(payload, dict) else ""
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            if store.get_draft(draft_id) is None:
                return Response.error(404, "draft not found")
            cancelled = service.cancel_followups(store, draft_id, reason=reason)
            out = [
                _draft_payload(
                    app.engine_settings,
                    d,
                    business_name=_business_name(repository, d.business_id),
                )
                for d in cancelled
            ]
        return Response.json({"cancelled": out})

    return handler


def set_campaign_status(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        campaign_id = _path_id(request)
        if campaign_id < 0:
            return Response.error(400, "invalid campaign id")
        payload = _json_object(request)
        if isinstance(payload, Response):
            return payload
        raw = str(payload.get("status", "")).strip().upper()
        try:
            status = CampaignStatus(raw)
        except ValueError:
            return Response.error(400, f"unknown campaign status: {raw or '(empty)'}")
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            try:
                campaign = service.set_campaign_status(store, campaign_id, status)
            except ValueError as exc:
                return Response.error(409, str(exc))
            except LookupError:
                return Response.error(404, "campaign not found")
        return Response.json(campaign)

    return handler


def send_campaign(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        campaign_id = _path_id(request)
        if campaign_id < 0:
            return Response.error(400, "invalid campaign id")
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            try:
                attempts = service.send_campaign(
                    store, app.engine_settings, campaign_id
                )
            except ValueError as exc:
                return Response.error(409, str(exc))
            except LookupError:
                return Response.error(404, "campaign not found")
        return Response.json({"attempts": attempts})

    return handler


def suppression(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            entries = store.list_suppression()
        return Response.json({"suppression": entries})

    return handler


def add_suppression(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        payload = _json_object(request)
        if isinstance(payload, Response):
            return payload
        email = str(payload.get("email", "")).strip()
        if not is_valid_email(email):
            return Response.error(400, "a valid email is required")
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            entry = service.suppress_recipient(
                store,
                email,
                reason=str(payload.get("reason", "manual")),
                note=str(payload.get("note", "")),
            )
        return Response.json(entry, status=201)

    return handler


def remove_suppression(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        email = request.query_one("email", "").strip()
        if not is_valid_email(email):
            return Response.error(400, "a valid email is required")
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            removed = store.remove_suppression(email)
        if not removed:
            return Response.error(404, "suppression entry not found")
        return Response.no_content()

    return handler


def list_permissions(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            permissions = store.list_permissions()
        return Response.json({"permissions": permissions})

    return handler


def create_permission(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        payload = _json_object(request)
        if isinstance(payload, Response):
            return payload
        try:
            with app.open_engine() as repository:
                store = OutreachStore(repository.db)
                permission = service.record_permission(
                    store,
                    email=str(payload.get("email", "")),
                    purpose=str(payload.get("purpose", "MARKETING")),
                    basis=str(payload.get("basis", "")),
                    evidence=str(payload.get("evidence", "")),
                    evidence_source=str(payload.get("evidence_source", "")),
                    recorded_by=str(payload.get("recorded_by", "")),
                )
        except (ValueError, KeyError) as exc:
            return Response.error(400, str(exc))
        return Response.json({"permission": permission}, status=201)

    return handler


def withdraw_permission_endpoint(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        email = request.query_one("email", "").strip()
        if not email:
            return Response.error(400, "email is required")
        purpose = request.query_one("purpose", "MARKETING").strip() or "MARKETING"
        try:
            with app.open_engine() as repository:
                store = OutreachStore(repository.db)
                withdrawn = service.withdraw_permission(
                    store, email=email, purpose=purpose
                )
        except LookupError:
            return Response.error(404, "permission not found")
        except ValueError:
            return Response.error(400, "invalid purpose")
        return Response.json({"permission": withdrawn})

    return handler


def record_outcome(app: DashboardApp) -> Handler:
    """Record one manual outcome step for a sent/replied draft.

    Stages are explicit and ordered by :mod:`app.outreach.service`: BOOKED,
    then ATTENDED or NO_SHOW, then CONVERTED or NOT_CONVERTED. An email send
    never calls this endpoint, so no booking is ever inferred from a send.
    """

    def handler(request: Request) -> Response:
        draft_id = _path_id(request)
        if draft_id < 0:
            return Response.error(400, "invalid draft id")
        payload = _json_object(request)
        if isinstance(payload, Response):
            return payload
        stage = str(payload.get("stage", "")).strip().upper()
        evidence = str(payload.get("evidence", "")).strip()
        evidence_source = str(payload.get("evidence_source", "")).strip()
        occurred_at = str(payload.get("occurred_at", "")).strip()
        notes = str(payload.get("notes", "")).strip()
        recorded_by = str(payload.get("recorded_by", "")).strip()
        try:
            with app.open_engine() as repository:
                store = OutreachStore(repository.db)
                if stage == "BOOKED":
                    outcome = service.record_booking(
                        store,
                        draft_id,
                        evidence=evidence,
                        evidence_source=evidence_source,
                        occurred_at=occurred_at,
                        notes=notes,
                        recorded_by=recorded_by,
                    )
                elif stage in ("ATTENDED", "NO_SHOW"):
                    outcome = service.record_attendance(
                        store,
                        draft_id,
                        attended=stage == "ATTENDED",
                        occurred_at=occurred_at,
                        notes=notes,
                        recorded_by=recorded_by,
                    )
                elif stage in ("CONVERTED", "NOT_CONVERTED"):
                    outcome = service.record_conversion(
                        store,
                        draft_id,
                        converted=stage == "CONVERTED",
                        occurred_at=occurred_at,
                        notes=notes,
                        recorded_by=recorded_by,
                    )
                else:
                    return Response.error(
                        400,
                        "stage must be BOOKED, ATTENDED, NO_SHOW, CONVERTED "
                        "or NOT_CONVERTED",
                    )
        except LookupError:
            return Response.error(404, "draft not found")
        except ValueError as exc:
            return Response.error(409, str(exc))
        return Response.json(
            {**to_jsonable(outcome), "stage": outcome.stage, "booked": outcome.booked},
            status=201,
        )

    return handler


def list_outcomes(app: DashboardApp) -> Handler:
    def handler(request: Request) -> Response:
        campaign_id = _path_id(request)
        if campaign_id < 0:
            return Response.error(400, "invalid campaign id")
        with app.open_engine() as repository:
            store = OutreachStore(repository.db)
            if store.get_campaign(campaign_id) is None:
                return Response.error(404, "campaign not found")
            outcomes = store.list_outcomes(campaign_id=campaign_id)
        return Response.json(
            {
                "outcomes": [
                    {**to_jsonable(o), "stage": o.stage, "booked": o.booked}
                    for o in outcomes
                ]
            }
        )

    return handler


def register(router: Router, app: DashboardApp) -> None:
    router.get("/api/outreach/config", app.guard(outreach_config(app)))
    router.get("/api/outreach/campaigns", app.guard(list_campaigns(app)))
    router.post(
        "/api/outreach/campaigns", app.guard(create_campaign(app), csrf=True)
    )
    router.get("/api/outreach/campaigns/{id}", app.guard(campaign_detail(app)))
    router.post(
        "/api/outreach/campaigns/{id}/approve",
        app.guard(approve_campaign(app), csrf=True),
    )
    router.post(
        "/api/outreach/campaigns/{id}/status",
        app.guard(set_campaign_status(app), csrf=True),
    )
    router.post(
        "/api/outreach/campaigns/{id}/queue",
        app.guard(queue_campaign(app), csrf=True),
    )
    router.post(
        "/api/outreach/campaigns/{id}/drafts",
        app.guard(generate_drafts(app), csrf=True),
    )
    router.post(
        "/api/outreach/campaigns/{id}/sales-drafts",
        app.guard(generate_sales_drafts(app), csrf=True),
    )
    router.post(
        "/api/outreach/campaigns/{id}/send",
        app.guard(send_campaign(app), csrf=True),
    )
    router.get("/api/outreach/drafts/{id}", app.guard(draft_detail(app)))
    router.post(
        "/api/outreach/drafts/{id}/outcome",
        app.guard(record_outcome(app), csrf=True),
    )
    router.get(
        "/api/outreach/campaigns/{id}/outcomes",
        app.guard(list_outcomes(app)),
    )
    router.post(
        "/api/outreach/drafts/{id}/recipient",
        app.guard(set_recipient(app), csrf=True),
    )
    router.post(
        "/api/outreach/drafts/{id}/edit", app.guard(edit_draft(app), csrf=True)
    )
    router.post(
        "/api/outreach/drafts/{id}/regenerate",
        app.guard(regenerate_draft(app), csrf=True),
    )
    router.post(
        "/api/outreach/drafts/{id}/approve", app.guard(approve_draft(app), csrf=True)
    )
    router.post(
        "/api/outreach/drafts/{id}/reject", app.guard(reject_draft(app), csrf=True)
    )
    router.post(
        "/api/outreach/drafts/{id}/reply", app.guard(mark_draft_replied(app), csrf=True)
    )
    router.post(
        "/api/outreach/drafts/{id}/bounce",
        app.guard(mark_draft_bounced(app), csrf=True),
    )
    router.post(
        "/api/outreach/drafts/{id}/followups",
        app.guard(schedule_followup(app), csrf=True),
    )
    router.post(
        "/api/outreach/drafts/{id}/followups/cancel",
        app.guard(cancel_followups(app), csrf=True),
    )
    router.post(
        "/api/outreach/campaigns/{id}/followups",
        app.guard(schedule_campaign_followups(app), csrf=True),
    )
    router.post(
        "/api/outreach/drafts/bulk", app.guard(bulk_review(app), csrf=True)
    )
    router.get("/api/outreach/suppression", app.guard(suppression(app)))
    router.post(
        "/api/outreach/suppression", app.guard(add_suppression(app), csrf=True)
    )
    router.delete(
        "/api/outreach/suppression",
        app.guard(remove_suppression(app), csrf=True),
    )
    router.get("/api/outreach/permissions", app.guard(list_permissions(app)))
    router.post(
        "/api/outreach/permissions", app.guard(create_permission(app), csrf=True)
    )
    router.delete(
        "/api/outreach/permissions",
        app.guard(withdraw_permission_endpoint(app), csrf=True),
    )


__all__ = ["register"]
