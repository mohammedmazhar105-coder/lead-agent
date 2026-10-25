from __future__ import annotations

from app.database.repository import Repository
from app.models import (
    Business,
    Classification,
    Confidence,
    Contact,
    EmailStatus,
    LeadScore,
    Location,
    ResearchOutcome,
    Signal,
    SignalCategory,
    SourceRecord,
)
from app.profile import build_business_profile

_PROFILE_FIELDS = {
    "name",
    "category",
    "website",
    "phone",
    "address",
    "city",
    "region",
    "country",
    "locations",
    "booking_channel",
    "appointment_model",
    "staff_public",
    "services_public",
    "hours_public",
    "contact_email",
    "decision_maker",
    "website_research",
}


def _business(repo: Repository, **kwargs):  # noqa: ANN001, ANN003
    defaults = {"name": "Acme Spa", "country": "US"}
    defaults.update(kwargs)
    business, _ = repo.upsert_business(Business(**defaults))
    assert business.id is not None
    return business


def _fields(profile) -> dict:  # noqa: ANN001
    return {field.key: field for field in profile.fields}


def test_unknown_business_has_no_profile(db) -> None:
    assert build_business_profile(Repository(db), 9999) is None


def test_empty_record_reports_gaps_without_inventing_values(db) -> None:
    repo = Repository(db)
    business = _business(repo, name="No Evidence At All", country="")

    profile = build_business_profile(repo, business.id)

    assert profile is not None
    assert {field.key for field in profile.fields} == _PROFILE_FIELDS
    fields = _fields(profile)
    # No provenance was retained, so even the name is only inferred.
    assert fields["name"].confidence is Confidence.INFERRED
    for key in _PROFILE_FIELDS - {"name"}:
        assert fields[key].confidence is Confidence.UNKNOWN
        assert fields[key].value == ""
    assert set(profile.gaps) == _PROFILE_FIELDS - {"name"}
    assert (profile.verified, profile.inferred, profile.unknown) == (0, 1, 16)
    assert profile.total == len(_PROFILE_FIELDS)
    assert profile.completeness_pct == 6
    assert profile.score is None
    assert profile.classification == ""


def test_full_record_is_classified_from_recorded_evidence(db) -> None:
    repo = Repository(db)
    business = _business(
        repo,
        website="https://acme.example",
        phone="+1 512 555 0100",
        address="1 Main St",
        city="Austin",
        region="TX",
        category="med spa",
        source="fixture",
        source_url="https://acme.example/",
    )
    repo.add_locations(
        business.id,
        [
            Location(
                business_id=business.id,
                name="Acme Austin",
                city="Austin",
                source_url="https://acme.example/locations",
            ),
            Location(
                business_id=business.id,
                name="Acme Dallas",
                city="Dallas",
                source_url="https://acme.example/locations",
            ),
        ],
    )
    repo.add_source(
        SourceRecord(
            business_id=business.id,
            source_type="website",
            source_url="https://acme.example/",
            provider="fixture",
            summary="home page",
        )
    )
    repo.add_signal(
        Signal(
            business_id=business.id,
            category=SignalCategory.OPERATIONAL,
            key="online_booking",
            value="present",
            evidence="Book your appointment online",
            confidence=Confidence.VERIFIED,
            source_url="https://acme.example/book",
            observed_at="2026-10-01T00:00:00+00:00",
        )
    )
    for key, category, confidence, evidence in (
        (
            "appointment_based",
            SignalCategory.SCALE,
            Confidence.VERIFIED,
            "By appointment only",
        ),
        (
            "has_staff_list",
            SignalCategory.SCALE,
            Confidence.VERIFIED,
            "Meet the team",
        ),
        (
            "services_rich",
            SignalCategory.SCALE,
            Confidence.VERIFIED,
            "Our services",
        ),
        (
            "hours_detail",
            SignalCategory.SCALE,
            Confidence.INFERRED,
            "Opening hours",
        ),
    ):
        repo.add_signal(
            Signal(
                business_id=business.id,
                category=category,
                key=key,
                value="present",
                evidence=evidence,
                confidence=confidence,
                source_url="https://acme.example/",
                observed_at="2026-10-02T00:00:00+00:00",
            )
        )
    repo.upsert_contact(
        Contact(
            business_id=business.id,
            full_name="Dana Owner",
            title="Owner",
            role_tier=1,
            email="dana@acme.example",
            email_status=EmailStatus.VERIFIED,
            confidence=Confidence.VERIFIED,
            source_url="https://acme.example/about",
            evidence="Dana Owner, Owner",
        )
    )
    repo.save_research_outcome(
        ResearchOutcome(
            business_id=business.id,
            source_url="https://acme.example/",
            outcome="success",
            pages_fetched=3,
            signals_added=2,
            created_at="2026-10-01T00:00:00+00:00",
        )
    )
    repo.save_score(
        LeadScore(
            business_id=business.id,
            total=78,
            classification=Classification.WARM,
            fit=20,
            complexity=20,
            automation=20,
            buying=18,
        )
    )

    profile = build_business_profile(repo, business.id)

    assert profile is not None
    fields = _fields(profile)
    assert fields["name"].value == "Acme Spa"
    assert fields["name"].confidence is Confidence.VERIFIED
    assert fields["category"].value == "med spa"
    assert fields["category"].confidence is Confidence.INFERRED
    assert fields["website"].value == "https://acme.example"
    assert fields["locations"].value == "2 location(s) recorded"
    assert fields["booking_channel"].value == "online booking"
    assert fields["booking_channel"].confidence is Confidence.VERIFIED
    assert fields["booking_channel"].evidence == "Book your appointment online"
    assert fields["booking_channel"].observed_at == "2026-10-01T00:00:00+00:00"
    assert fields["appointment_model"].value == "appointment-based"
    assert fields["appointment_model"].confidence is Confidence.VERIFIED
    assert fields["staff_public"].value == "staff/team published"
    assert fields["services_public"].value == "service/treatment menu published"
    assert fields["hours_public"].value == "opening hours published"
    assert fields["hours_public"].confidence is Confidence.INFERRED
    assert fields["hours_public"].observed_at == "2026-10-02T00:00:00+00:00"
    assert fields["decision_maker"].value == "Dana Owner (Owner)"
    assert fields["decision_maker"].confidence is Confidence.VERIFIED
    assert fields["contact_email"].value == "dana@acme.example"
    assert fields["contact_email"].confidence is Confidence.VERIFIED
    assert fields["website_research"].value == "researched 3 page(s), 2 signal(s)"
    assert fields["website_research"].confidence is Confidence.VERIFIED
    assert fields["website_research"].observed_at == "2026-10-01T00:00:00+00:00"
    assert profile.gaps == ()
    assert (profile.verified, profile.inferred, profile.unknown) == (15, 2, 0)
    assert profile.completeness_pct == 100
    assert profile.score == 78
    assert profile.classification == "WARM"
    assert profile.signal_count == 5
    assert profile.location_count == 2
    assert profile.source_count == 1
    assert profile.contact_count == 1
    # Every recorded field must show when it was observed, so the UI/export can
    # distinguish fresh evidence from stale evidence.
    assert all(field.observed_at for field in profile.fields if field.known)


def test_unverified_contacts_are_never_upgraded(db) -> None:
    repo = Repository(db)
    business = _business(repo, source="fixture", source_url="https://acme.example/")
    repo.upsert_contact(
        Contact(
            business_id=business.id,
            full_name="Sam Maybe",
            title="Manager",
            role_tier=2,
            email="sam@acme.example",
            email_status=EmailStatus.UNKNOWN,
            confidence=Confidence.UNKNOWN,
            source_url="https://acme.example/contact",
        )
    )

    profile = build_business_profile(repo, business.id)

    assert profile is not None
    fields = _fields(profile)
    assert fields["decision_maker"].value == "Sam Maybe (Manager)"
    assert fields["decision_maker"].confidence is Confidence.UNKNOWN
    assert fields["contact_email"].confidence is Confidence.UNKNOWN
    assert fields["contact_email"].value == ""
    assert "decision_maker" in profile.gaps
    assert "contact_email" in profile.gaps


def test_invalid_email_is_not_reported_as_a_contact(db) -> None:
    repo = Repository(db)
    business = _business(repo, source="fixture", source_url="https://acme.example/")
    repo.upsert_contact(
        Contact(
            business_id=business.id,
            full_name="Robin Retired",
            email="robin@acme.example",
            email_status=EmailStatus.INVALID,
            confidence=Confidence.VERIFIED,
            source_url="https://acme.example/team",
        )
    )

    profile = build_business_profile(repo, business.id)

    assert profile is not None
    fields = _fields(profile)
    assert fields["decision_maker"].value == "Robin Retired"
    assert fields["contact_email"].value == ""
    assert "contact_email" in profile.gaps


def test_inferred_booking_signal_keeps_its_confidence(db) -> None:
    repo = Repository(db)
    business = _business(repo, source="fixture", source_url="https://acme.example/")
    repo.add_signal(
        Signal(
            business_id=business.id,
            category=SignalCategory.OPERATIONAL,
            key="call_to_book",
            value="call to book",
            evidence="Call us to book",
            confidence=Confidence.INFERRED,
            source_url="https://acme.example/",
        )
    )

    profile = build_business_profile(repo, business.id)

    assert profile is not None
    fields = _fields(profile)
    assert fields["booking_channel"].value == "phone / manual booking"
    assert fields["booking_channel"].confidence is Confidence.INFERRED


def test_research_outcome_reports_latest_attempt(db) -> None:
    repo = Repository(db)
    business = _business(repo, source="fixture", source_url="https://acme.example/")
    repo.save_research_outcome(
        ResearchOutcome(
            business_id=business.id,
            source_url="https://acme.example/",
            outcome="failure",
            reason="HTTP 403",
            created_at="2026-10-01T00:00:00+00:00",
        )
    )
    repo.save_research_outcome(
        ResearchOutcome(
            business_id=business.id,
            source_url="https://acme.example/",
            outcome="skipped_no_website",
            reason="no website",
            created_at="2026-10-02T00:00:00+00:00",
        )
    )

    profile = build_business_profile(repo, business.id)

    assert profile is not None
    assert _fields(profile)["website_research"].value == (
        "not researched: no website recorded"
    )
    assert _fields(profile)["website_research"].confidence is Confidence.VERIFIED


def test_research_failure_keeps_reason_and_never_invents_success(db) -> None:
    repo = Repository(db)
    business = _business(repo, source="fixture", source_url="https://acme.example/")
    repo.save_research_outcome(
        ResearchOutcome(
            business_id=business.id,
            source_url="https://acme.example/",
            outcome="failure",
            reason="HTTP 403",
            created_at="2026-10-01T00:00:00+00:00",
        )
    )

    profile = build_business_profile(repo, business.id)

    assert profile is not None
    field = _fields(profile)["website_research"]
    assert field.value == "research failed: HTTP 403"
    assert field.confidence is Confidence.VERIFIED
    assert field.evidence == "research outcome: failure"
