"""End-to-end browser tests for the local dashboard.

These exercise the real SPA against a live loopback server, covering the
critical user journeys: authentication shell, overview, prospect exploration
and scoring, bulk jobs, discovery, settings and exports.
"""

from __future__ import annotations

import re

from playwright.sync_api import Page, expect


def test_auto_login_shell(page: Page, app_url: str) -> None:
    page.goto(app_url + "/")
    expect(page.locator("#topbar")).to_be_visible()
    expect(page.locator("#nav a")).to_have_count(5)
    expect(page.locator("#health-text")).to_have_text("online", timeout=15000)


def test_overview_renders_funnel(page: Page, app_url: str) -> None:
    page.goto(app_url + "/#/overview")
    expect(page.get_by_role("heading", name="Overview")).to_be_visible()
    expect(page.locator(".stat").first).to_be_visible()
    expect(page.get_by_text("Classifications")).to_be_visible()


def test_prospect_drawer_and_score(page: Page, app_url: str) -> None:
    page.goto(app_url + "/#/prospects")
    row = page.locator("table tbody tr").first
    expect(row).to_contain_text("E2E Med Spa")
    row.click()
    expect(page.locator(".drawer h2")).to_contain_text("E2E Med Spa")

    page.locator(".drawer .btn", has_text="Score now").click()
    expect(page.locator(".toast .t-title")).to_have_text("Scored", timeout=15000)

    close = page.locator(".drawer .btn.close")
    if close.count():
        close.click()


def test_bulk_score_navigates_to_jobs(page: Page, app_url: str) -> None:
    page.on("dialog", lambda dialog: dialog.accept())
    page.goto(app_url + "/#/prospects")
    page.get_by_role("button", name="Score all").click()
    expect(page).to_have_url(re.compile(r"#/jobs"))
    expect(page.locator(".job-row .job-type").first).to_contain_text("score", timeout=15000)


def test_discover_queues_job(page: Page, app_url: str) -> None:
    page.goto(app_url + "/#/discover")
    page.locator("select").select_option("fixture")
    page.get_by_role("button", name="Start discovery").click()
    expect(page.locator(".toast .t-title")).to_have_text("Discovery queued", timeout=15000)
    expect(page).to_have_url(re.compile(r"#/jobs"))


def test_settings_shows_config(page: Page, app_url: str) -> None:
    page.goto(app_url + "/#/settings")
    expect(page.get_by_role("heading", name="Scoring bands")).to_be_visible()
    expect(page.get_by_role("heading", name="Packages")).to_be_visible()
    expect(page.locator("table tbody tr").first).to_be_visible()


def test_export_csv_download(page: Page, app_url: str) -> None:
    page.goto(app_url + "/#/settings")
    with page.expect_download() as info:
        page.get_by_role("link", name="Download CSV").click()
    download = info.value
    assert download.suggested_filename.endswith(".csv")
