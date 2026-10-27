"""Contact extraction, decision-maker ranking and email-state semantics.

Fixtures are inline pages (duck-typed: ``url``/``text``/``html``) so nothing
here touches the network; the production path reuses the SSRF/robots-guarded
fetcher, which is covered separately.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.contacts.extract import (
    apply_pattern_inference,
    extract_contacts,
    extract_contacts_with_report,
)
from app.contacts.roles import effective_tier, match_role_tier, rank_contacts
from app.models import Business, Confidence, Contact, EmailStatus


@dataclass
class Page:
    url: str
    text: str
    html: str = ""


def _business(**overrides) -> Business:
    base = {
        "id": 6,
        "name": "Ava Spa & Nails",
        "website": "https://avaspa.com",
        "domain": "avaspa.com",
        "city": "Austin",
    }
    base.update(overrides)
    return Business(**base)


# --- role tiers -----------------------------------------------------------


def test_role_tiers_follow_decision_maker_priority() -> None:
    assert match_role_tier("Owner") == 1
    assert match_role_tier("Founder & Managing Partner") == 1
    assert match_role_tier("CEO") == 2
    assert match_role_tier("President") == 2
    assert match_role_tier("COO") == 3
    assert match_role_tier("Director of Operations") == 3
    assert match_role_tier("Regional Operations Manager") == 3
    assert match_role_tier("Head of Marketing") == 5
    assert match_role_tier("Chief Technology Officer") == 5
    assert match_role_tier("Lead Esthetician") is None


def test_franchise_owner_is_not_matched_as_plain_owner() -> None:
    # "Franchise Owner" contains "owner": the franchise tier must win.
    assert match_role_tier("Franchise Owner") == 4
    assert match_role_tier("Franchise Operator") == 4


# --- extraction -----------------------------------------------------------


def test_extracts_named_owner_and_published_email_as_verified() -> None:
    page = Page(
        url="https://avaspa.com/about",
        text=(
            "Our Team\n"
            "Jane Roe, Owner\n"
            "Contact Jane at jane.roe@avaspa.com for partnerships.\n"
        ),
        html='<a href="mailto:jane.roe@avaspa.com">Email Jane</a>',
    )
    candidates = extract_contacts([page], _business())
    owner = next(c for c in candidates if c.full_name == "Jane Roe")
    assert owner.role_tier == 1
    assert owner.email == "jane.roe@avaspa.com"
    assert owner.email_status is EmailStatus.VERIFIED
    assert owner.confidence is Confidence.VERIFIED
    assert owner.source_url == "https://avaspa.com/about"
    # Provenance: the evidence quotes the page text around the observation.
    assert "Jane Roe" in owner.evidence
    assert "email observed" in owner.evidence


def test_generic_mailbox_becomes_fallback_contact() -> None:
    page = Page(
        url="https://avaspa.com/contact",
        text="Questions? Email us at info@avaspa.com or call the front desk.",
    )
    candidates = extract_contacts([page], _business())
    assert len(candidates) == 1
    generic = candidates[0]
    assert generic.full_name == ""
    assert generic.title == "General business contact"
    assert generic.role_tier == 6
    assert generic.email == "info@avaspa.com"
    assert generic.email_status is EmailStatus.VERIFIED


def test_person_found_without_email_is_unknown() -> None:
    page = Page(url="https://avaspa.com/team", text="Meet the team\nJane Roe, Owner\n")
    candidates = extract_contacts([page], _business())
    owner = next(c for c in candidates if c.full_name == "Jane Roe")
    assert owner.email == ""
    assert owner.email_status is EmailStatus.UNKNOWN


def test_generic_row_disappears_when_address_belongs_to_a_person() -> None:
    page = Page(
        url="https://avaspa.com/team",
        text="Jane Roe, Owner\nReach Jane at jane.roe@avaspa.com\n",
    )
    candidates = extract_contacts([page], _business())
    assert [c.full_name for c in candidates] == ["Jane Roe"]
    assert candidates[0].email == "jane.roe@avaspa.com"


def test_business_name_is_not_mistaken_for_a_person() -> None:
    page = Page(
        url="https://avaspa.com/about",
        text="AVA SPA & NAILS\nOwner: Ava Spa & Nails\n",
    )
    candidates = extract_contacts([page], _business())
    assert all(c.full_name != "Ava Spa & Nails" for c in candidates)


def test_placeholder_and_reserved_domains_are_ignored() -> None:
    page = Page(
        url="https://avaspa.com/contact",
        text="yourname@avaspa.com name@example.com real@avaspa.com",
    )
    candidates = extract_contacts([page], _business())
    emails = [c.email for c in candidates]
    assert emails == ["real@avaspa.com"]


def test_layout_labels_are_not_person_names() -> None:
    page = Page(
        url="https://avaspa.com/contact",
        text="Contact Us\nOwner\nBook Now\nFounder\n",
    )
    candidates = extract_contacts([page], _business())
    assert candidates == []


def test_duplicate_people_across_pages_keep_strongest_observation() -> None:
    pages = [
        Page(url="https://avaspa.com/team", text="Jane Roe, Owner\n"),
        Page(
            url="https://avaspa.com/contact",
            text="Jane Roe, Owner\njane.roe@avaspa.com\n",
        ),
    ]
    candidates = extract_contacts(pages, _business())
    assert len(candidates) == 1
    assert candidates[0].email == "jane.roe@avaspa.com"
    assert candidates[0].email_status is EmailStatus.VERIFIED


# --- attribution and evidence accounting ----------------------------------


def _sev_laser() -> Business:
    """The stored shape of business 10: a single Austin location whose
    recorded domain is ``sevlaser.com`` but whose fetched site redirects to
    a sibling chain operated on a different domain (anonymized here as
    ``example.com``)."""
    return _business(
        id=10,
        name="SEV Laser",
        website="https://sevlaser.com/austin/",
        domain="sevlaser.com",
        address="208 Colorado Street",
        city="Austin",
        region="Texas",
        country="US",
    )


def test_sibling_chain_locations_page_does_not_contaminate_single_location() -> None:
    """Regression: a sibling chain's locations index must not donate every
    generic mailbox to a single-location business (business 10)."""
    index = Page(
        url="https://www.example.com/locations",
        text=(
            "Locations\n"
            "Chandler 2780 W Chandler Blvd chandler@example.com\n"
            "Bakersfield 12826 Stockdale Hwy bakersfield@example.com\n"
            "Scottsdale 7014 E Camelback Rd scottsdale@example.com\n"
            "Questions? Email info@example.com\n"
        ),
    )
    austin = Page(
        url="https://www.example.com/locations/downtown-austin",
        text=(
            "Hair Removal + Skin Care Experts in Austin, TX\n"
            "208 Colorado St Austin TX 78701 austin@example.com\n"
        ),
    )
    report = extract_contacts_with_report([index, austin], _sev_laser())

    assert [c.email for c in report.candidates] == ["austin@example.com"]
    # Every index-page mailbox is rejected; the genuinely location-matched
    # Austin mailbox survives even though the landing domain differs.
    assert report.rejected == 4
    assert report.rejected_by_reason == {"insufficient_attribution": 4}


def test_exact_business_domain_address_is_attributed() -> None:
    page = Page(url="https://avaspa.com/contact", text="Email info@avaspa.com")
    report = extract_contacts_with_report([page], _business())
    assert [c.email for c in report.candidates] == ["info@avaspa.com"]
    assert report.rejected == 0


def test_business_domain_subdomain_address_is_attributed() -> None:
    page = Page(url="https://avaspa.com/contact", text="Email team@mail.avaspa.com")
    report = extract_contacts_with_report([page], _business())
    assert [c.email for c in report.candidates] == ["team@mail.avaspa.com"]


def test_alternate_domain_on_the_business_own_site_is_attributed() -> None:
    """The recorded domain is the trust anchor: its own page may publish a
    legitimate alternate brand domain."""
    page = Page(
        url="https://avaspa.com/contact",
        text="Email info@ava-spa-group.com",
    )
    report = extract_contacts_with_report([page], _business())
    assert [c.email for c in report.candidates] == ["info@ava-spa-group.com"]


def test_alternate_domain_with_location_evidence_is_attributed() -> None:
    """A redirected/alternate host is accepted only with location evidence."""
    page = Page(
        url="https://ava-spa-group.com/austin",
        text="Austin, TX studio. Email info@ava-spa-group.com",
    )
    report = extract_contacts_with_report([page], _business())
    assert [c.email for c in report.candidates] == ["info@ava-spa-group.com"]


def test_address_number_and_street_corroborate_a_location_page() -> None:
    page = Page(
        url="https://sibling-chain.example/locations/downtown",
        text="Book now 208 Colorado St austin@other-mail.com",
    )
    report = extract_contacts_with_report([page], _sev_laser())
    assert [c.email for c in report.candidates] == ["austin@other-mail.com"]


def test_wrong_location_evidence_is_rejected() -> None:
    page = Page(
        url="https://ava-spa-group.com/chandler",
        text="Chandler, AZ studio. Email chandler@ava-spa-group.com",
    )
    report = extract_contacts_with_report([page], _business())
    assert report.candidates == ()
    assert report.rejected_by_reason == {"insufficient_attribution": 1}


def test_missing_location_evidence_is_rejected() -> None:
    page = Page(
        url="https://ava-spa-group.com/contact",
        text="Email info@ava-spa-group.com",
    )
    report = extract_contacts_with_report([page], _business())
    assert report.candidates == ()
    assert report.rejected == 1


def test_generic_mailbox_versus_location_mailbox_on_a_locations_page() -> None:
    page = Page(
        url="https://ava-spa-group.com/locations",
        text=(
            "Austin, TX 208 Colorado St austin@ava-spa-group.com\n"
            + (" " * 200)
            + "General questions info@ava-spa-group.com\n"
        ),
    )
    report = extract_contacts_with_report([page], _business())
    emails = [c.email for c in report.candidates]
    assert emails == ["austin@ava-spa-group.com"]
    assert report.rejected == 1


def test_rejected_address_leaves_a_named_person_unknown() -> None:
    page = Page(
        url="https://sibling-chain.com/team",
        text="Jane Roe, Owner\nEmail jane.roe@other-brand.com\n",
    )
    report = extract_contacts_with_report([page], _business())
    jane = next(c for c in report.candidates if c.full_name == "Jane Roe")
    assert jane.email == ""
    assert jane.email_status is EmailStatus.UNKNOWN
    assert report.rejected == 1
    assert report.rejected_by_reason == {"insufficient_attribution": 1}


def test_rejections_are_counted_once_per_page_and_split_by_reason() -> None:
    page = Page(
        url="https://other-brand.com/contact",
        text=(
            "info@other-brand.com info@other-brand.com "
            "yourname@avaspa.com\n"
        ),
    )
    report = extract_contacts_with_report([page], _business())
    assert report.candidates == ()
    assert report.rejected == 2
    assert report.rejected_by_reason == {
        "insufficient_attribution": 1,
        "invalid_or_placeholder": 1,
    }


def test_same_rejected_mailbox_on_two_pages_counts_twice() -> None:
    pages = [
        Page(url="https://other-brand.com/a", text="info@other-brand.com"),
        Page(url="https://other-brand.com/b", text="info@other-brand.com"),
    ]
    report = extract_contacts_with_report(pages, _business())
    assert report.rejected == 2
    assert report.rejected_by_reason == {"insufficient_attribution": 2}


def test_rejected_mentions_on_one_page_count_once_per_address() -> None:
    page = Page(
        url="https://other-brand.com/contact",
        text="info@other-brand.com and info@other-brand.com again",
    )
    report = extract_contacts_with_report([page], _business())
    assert report.rejected == 1


# --- pattern inference (opt-in) -------------------------------------------


def test_pattern_inference_derives_inferred_addresses_only_with_a_sample() -> None:
    page = Page(
        url="https://avaspa.com/team",
        text="Sam Lee, Founder\nsam.lee@avaspa.com\nJane Roe, Owner\n",
    )
    candidates = extract_contacts([page], _business())
    with_inference = apply_pattern_inference(candidates, domain="avaspa.com")
    jane = next(c for c in with_inference if c.full_name == "Jane Roe")
    assert jane.email == "jane.roe@avaspa.com"
    assert jane.email_status is EmailStatus.INFERRED
    assert jane.confidence is Confidence.INFERRED
    assert "derived from observed pattern" in jane.evidence
    # The observed address stays separate and verified: the attribute is
    # never invented, only derived and marked for review.
    sam = next(c for c in with_inference if c.full_name == "Sam Lee")
    assert sam.email == "sam.lee@avaspa.com"
    assert sam.email_status is EmailStatus.VERIFIED


def test_pattern_inference_does_nothing_without_an_observed_sample() -> None:
    page = Page(url="https://avaspa.com/team", text="Jane Roe, Owner\n")
    candidates = extract_contacts([page], _business())
    assert apply_pattern_inference(candidates, domain="avaspa.com") == candidates


# --- ranking -------------------------------------------------------------


def _contact(**overrides) -> Contact:
    base = {
        "id": 1,
        "business_id": 6,
        "full_name": "Jane Roe",
        "title": "Owner",
        "role_tier": 1,
        "email": "jane@avaspa.com",
        "email_status": EmailStatus.VERIFIED,
        "confidence": Confidence.VERIFIED,
        "source_url": "https://avaspa.com/team",
    }
    base.update(overrides)
    return Contact(**base)


def test_owner_outranks_general_fallback() -> None:
    contacts = [
        _contact(id=1, full_name="", title="General business contact", role_tier=6),
        _contact(id=2, full_name="Jane Roe", role_tier=1),
    ]
    ranked = rank_contacts(contacts, business_domain="avaspa.com")
    assert ranked[0].id == 2


def test_local_franchise_operator_outranks_external_corporate_ceo() -> None:
    corporate = _contact(
        id=1,
        full_name="Chris Corp",
        title="CEO",
        role_tier=2,
        source_url="https://nationalbrand.com/leadership",
        email="chris@nationalbrand.com",
    )
    local = _contact(
        id=2,
        full_name="Sam Lee",
        title="Franchise Owner",
        role_tier=4,
        source_url="https://avaspa.com/team",
        email="sam@avaspa.com",
    )
    assert effective_tier(corporate, "avaspa.com") == 5
    assert effective_tier(local, "avaspa.com") == 4
    ranked = rank_contacts([corporate, local], business_domain="avaspa.com")
    assert ranked[0].id == 2


def test_same_domain_corporate_title_keeps_its_tier() -> None:
    ceo = _contact(
        id=1, title="CEO", role_tier=2, source_url="https://avaspa.com/about"
    )
    assert effective_tier(ceo, "avaspa.com") == 2


def test_verified_email_outranks_inferred_within_a_tier() -> None:
    verified = _contact(id=1, email="owner@avaspa.com")
    inferred = _contact(
        id=2,
        email="bogus@avaspa.com",
        email_status=EmailStatus.INFERRED,
        confidence=Confidence.INFERRED,
    )
    ranked = rank_contacts([inferred, verified], business_domain="avaspa.com")
    assert ranked[0].id == 1


def test_invalid_address_sinks_within_a_tier() -> None:
    unknown = _contact(id=1, email="", email_status=EmailStatus.UNKNOWN)
    invalid = _contact(id=2, email="dead@avaspa.com", email_status=EmailStatus.INVALID)
    ranked = rank_contacts([invalid, unknown], business_domain="avaspa.com")
    assert [c.id for c in ranked] == [1, 2]


def test_ranking_is_deterministic_for_equal_contacts() -> None:
    contacts = [_contact(id=5), _contact(id=3), _contact(id=4)]
    first = [c.id for c in rank_contacts(contacts, business_domain="avaspa.com")]
    second = [c.id for c in rank_contacts(contacts, business_domain="avaspa.com")]
    assert first == second == [3, 4, 5]


# --- attribution must stay local to the role occurrence --------------------


def _flat_salon_page() -> Page:
    """A flattened homepage like the reproduced real-world case: site
    header, nav and marketing prose all on ONE physical line, with the
    site slogan ('Austin's Favorite Aveda') thousands of characters away
    from the only role word ('founder' inside prose about Aveda itself)."""
    filler = "we cut color and style every day at our little studio " * 90
    text = (
        "Maximum FX Salon - Austin's Favorite Aveda Salon 0 Skip to Content "
        "Services Haircuts Hair Color Gift Cards Contact Us "
        + filler
        + "We partnered with a product house because of a standard their "
        "founder never stopped repeating. Horst Rechelbacher, founder of "
        "the product house, was famous for testing everything himself."
    )
    return Page(url="https://avaspa.com/", text=text)


def test_slogan_far_from_role_text_is_never_attributed_to_it() -> None:
    candidates = extract_contacts([_flat_salon_page()], _business())
    names = [c.full_name for c in candidates]
    assert "Austin's Favorite Aveda" not in names


def test_no_verified_owner_is_claimed_from_the_flat_salon_page() -> None:
    # The reproduced defect was a tier-1 VERIFIED "person" carrying the
    # slogan. Nothing on the flat page is genuinely attributable, so no
    # tier-1 name may be claimed from the distant header either.
    candidates = extract_contacts([_flat_salon_page()], _business())
    slogan_rows = [
        c for c in candidates if c.full_name == "Austin's Favorite Aveda"
    ]
    assert all(
        row.confidence is not Confidence.VERIFIED for row in slogan_rows
    )


def test_name_thousands_of_chars_from_role_is_not_attributed() -> None:
    filler = "walk walk-ins welcome pre booking notes 0 1 2 3 4 5 6 7 8 9 " * 60
    page = Page(
        url="https://avaspa.com/story",
        text="Kip Marlow " + filler + "our founder believed in great hair.",
    )
    candidates = extract_contacts([page], _business())
    assert all(c.full_name != "Kip Marlow" for c in candidates)


def test_flattened_page_name_near_role_is_still_extracted() -> None:
    # name sits ~70 chars before the role on the same physical line:
    # the bounded role neighborhood must still find it.
    text = "x " * 30 + "Jane Roe, Owner of the studio."
    page = Page(url="https://avaspa.com/team", text=text)
    candidates = extract_contacts([page], _business())
    owner = next(c for c in candidates if c.full_name == "Jane Roe")
    assert owner.role_tier == 1
    assert owner.confidence is Confidence.VERIFIED


def test_possessive_marketing_phrase_next_to_role_is_rejected() -> None:
    page = Page(
        url="https://avaspa.com/about",
        text="Austin's Favorite Aveda, Owner-run since day one.",
    )
    candidates = extract_contacts([page], _business())
    for candidate in candidates:
        assert "'s" not in candidate.full_name


def test_american_irish_surnames_with_apostrophes_still_extract() -> None:
    page = Page(
        url="https://avaspa.com/team",
        text="Conor O'Neil, Owner\nSinead O'Sullivan, Founder\n",
    )
    candidates = extract_contacts([page], _business())
    names = [c.full_name for c in candidates]
    assert "Conor O'Neil" in names
    assert "Sinead O'Sullivan" in names
