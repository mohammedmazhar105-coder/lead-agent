"""Lead Agent command-line interface.

Every command is a thin wrapper over the library packages; no business logic
lives here. Exit codes: 0 success, 1 handled error, 2 usage error.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from app.config.defaults import load_categories, load_packages, normalize_category
from app.config.settings import Settings
from app.database.db import Database
from app.database.repository import Repository
from app.discovery.base import DiscoveryRequest, ingest_discovered
from app.discovery.registry import get_provider, known_providers
from app.discovery.selection import resolve_selection
from app.exporters.csv_exporter import export_csv
from app.exporters.json_exporter import export_json
from app.exporters.leads import build_lead_rows
from app.logging_utils import get_logger
from app.opportunities.ai import AiCallBudget
from app.opportunities.analyze import analyze_business
from app.research.service import research_business
from app.scoring.engine import score_business

logger = get_logger(__name__)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lead-agent",
        description=(
            "Local B2B lead discovery, research, scoring and export. "
            "No outreach, no messaging, no contact harvesting."
        ),
    )
    sub = parser.add_subparsers(dest="command")

    discover = sub.add_parser("discover", help="discover businesses (OSM or fixture)")
    discover.add_argument("--country", required=True, help="US or UK")
    discover.add_argument("--region", default="", help="state/county")
    discover.add_argument("--city", default="", help="city (preferred geocode target)")
    discover.add_argument("--category", default="", help="target category")
    discover.add_argument("--limit", type=int, default=50, help="max results")
    discover.add_argument(
        "--provider",
        default="",
        help=f"discovery provider: {', '.join(known_providers())} (default: configured)",
    )
    discover.add_argument("--fixture", default="", help="fixture file for --provider fixture")

    research = sub.add_parser("research", help="fetch websites and extract signals")
    _target_args(research)

    score = sub.add_parser("score", help="score businesses from recorded evidence")
    _target_args(score)

    analyze = sub.add_parser("analyze", help="build opportunity analysis for businesses")
    _target_args(analyze)
    analyze.add_argument("--ai", action="store_true", help="use AI analysis (must be enabled)")

    analyze.add_argument(
        "--small",
        action="store_true",
        help="with --ai, use the smaller local model (settings.ai_small_model)",
    )

    show = sub.add_parser("show", help="show one business with score and analysis")
    show.add_argument("--business-id", type=int, required=True)

    export = sub.add_parser("export", help="export scored leads")
    export.add_argument(
        "--format", choices=["csv", "json", "both"], default="csv", help="export format"
    )

    sub.add_parser("packages", help="list automation packages and prices")
    return parser


def _target_args(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--business-id", type=int, help="single business id")
    group.add_argument("--all", action="store_true", help="all stored businesses")


def main(argv: Sequence[str] | None = None, *, settings: Settings | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    settings = settings or Settings.from_env()
    parser = _build_parser()
    if not args_list:
        parser.print_help(sys.stderr)
        return 2
    try:
        args = parser.parse_args(args_list)
    except SystemExit as exc:  # argparse already printed the message
        return int(exc.code or 2)
    if not args.command:
        parser.print_help(sys.stderr)
        return 2
    try:
        return _dispatch(args, settings)
    except (ValueError, LookupError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        logger.error("cli.error command=%s error=%s", args.command, exc)
        return 1


def _dispatch(args: argparse.Namespace, settings: Settings) -> int:
    handlers = {
        "discover": _cmd_discover,
        "research": _cmd_research,
        "score": _cmd_score,
        "analyze": _cmd_analyze,
        "show": _cmd_show,
        "export": _cmd_export,
        "packages": _cmd_packages,
    }
    handler = handlers.get(args.command)
    if handler is None:
        print(f"error: unknown command {args.command!r}", file=sys.stderr)
        return 2
    return handler(args, settings)


def _open_repository(settings: Settings) -> tuple[Database, Repository]:
    database = Database(settings.db_path)
    database.initialize()
    return database, Repository(database)


def _targets(args: argparse.Namespace, repository: Repository) -> list[int]:
    if args.business_id is not None:
        return [args.business_id]
    return [b.id for b in repository.list_businesses() if b.id is not None]


def _cmd_discover(args: argparse.Namespace, settings: Settings) -> int:
    categories_config = load_categories(settings.categories_file or None)
    country = (args.country or "").strip().upper()
    supported = {
        str(c).strip().upper() for c in categories_config.get("supported_countries", [])
    }
    if country not in supported:
        print(
            f"error: unsupported country {args.country!r} "
            f"(supported: {', '.join(sorted(supported))})",
            file=sys.stderr,
        )
        return 2
    selection = resolve_selection(
        provider=args.provider,
        fixture=args.fixture,
        configured_fixture=settings.fixture_file,
    )
    provider_name = selection.provider or settings.discovery_provider
    if selection.fixture:
        settings = replace(settings, fixture_file=selection.fixture)
    provider = get_provider(provider_name, settings)
    request = DiscoveryRequest(
        country=args.country,
        region=args.region,
        city=args.city,
        category=normalize_category(args.category, categories_config),
        limit=args.limit,
    )
    discovered = provider.discover(request)
    database, repository = _open_repository(settings)
    try:
        results = ingest_discovered(repository, discovered)
    finally:
        database.close()
    new_count = sum(1 for _, created in results if created)
    print(f"provider={provider.name} discovered={len(discovered)} new={new_count}")
    return 0


def _cmd_research(args: argparse.Namespace, settings: Settings) -> int:
    failed = False
    database, repository = _open_repository(settings)
    try:
        for business_id in _targets(args, repository):
            try:
                result = research_business(repository, business_id, settings)
            except LookupError:
                raise
            except Exception as exc:  # noqa: BLE001 - one record must not abort the batch
                detail = " ".join(str(exc).split()) or exc.__class__.__name__
                print(
                    f"business_id={business_id} research_failed error={detail}",
                    file=sys.stderr,
                )
                logger.error(
                    "cli.research_failed business_id=%s error=%s", business_id, detail
                )
                failed = True
                continue
            if result.skipped_reason:
                print(f"business_id={business_id} skipped={result.skipped_reason}")
            elif result.outcome == "no_extractable_text":
                # HTTP succeeded but nothing readable was extracted; this is not
                # a full research success, so surface it distinctly.
                print(
                    f"business_id={business_id} no_extractable_text "
                    f"pages={result.pages_fetched} signals={result.signals_added}",
                    file=sys.stderr,
                )
                failed = True
            elif result.pages_fetched == 0:
                # A website that yielded no pages and no skips is a failed
                # research: surface it loudly instead of reporting success.
                print(
                    f"business_id={business_id} research_failed "
                    f"pages=0 signals={result.signals_added} "
                    f"fetch_failures={result.fetch_failures}",
                    file=sys.stderr,
                )
                failed = True
            else:
                print(
                    f"business_id={business_id} pages={result.pages_fetched} "
                    f"signals={result.signals_added} "
                    f"fetch_failures={result.fetch_failures}"
                )
    except LookupError:
        raise
    finally:
        database.close()
    return 1 if failed else 0


def _cmd_score(args: argparse.Namespace, settings: Settings) -> int:
    database, repository = _open_repository(settings)
    try:
        for business_id in _targets(args, repository):
            score = score_business(repository, business_id, settings)
            print(
                f"business_id={business_id} total={score.total} "
                f"classification={score.classification} fit={score.fit} "
                f"complexity={score.complexity} automation={score.automation} "
                f"buying={score.buying}"
            )
    finally:
        database.close()
    return 0


def _cmd_analyze(args: argparse.Namespace, settings: Settings) -> int:
    database, repository = _open_repository(settings)
    failed = False
    if args.ai and args.small:
        # Smaller local model for faster / lower-resource runs.
        settings = replace(settings, ai_model=settings.ai_small_model)
    budget = AiCallBudget(settings.ai_max_calls) if args.ai else None
    try:
        for business_id in _targets(args, repository):
            try:
                opportunity = analyze_business(
                    repository, business_id, settings, use_ai=args.ai, budget=budget
                )
            except ValueError as exc:
                print(
                    f"business_id={business_id} analyze_failed error={exc}",
                    file=sys.stderr,
                )
                logger.error("cli.analyze_failed business_id=%s error=%s", business_id, exc)
                failed = True
                continue
            print(
                f"business_id={business_id} type={opportunity.analysis_type} "
                f"package={opportunity.recommended_package} "
                f"price_usd={opportunity.package_price_usd} "
                f"pains={len(opportunity.pain_points)} "
                f"opportunities={len(opportunity.opportunities)} "
                f"confidence={opportunity.confidence}"
            )
    finally:
        database.close()
    return 1 if failed else 0


def _cmd_show(args: argparse.Namespace, settings: Settings) -> int:
    database, repository = _open_repository(settings)
    try:
        business = repository.get_business(args.business_id)
        if business is None:
            raise LookupError(f"business {args.business_id} not found")
        assert business.id is not None
        print(f"business_id={business.id} name={business.name!r}")
        print(
            f"category={business.category!r} city={business.city!r} "
            f"country={business.country!r}"
        )
        print(f"website={business.website or '-'} phone={business.phone or '-'}")
        score = repository.latest_score(business.id)
        if score:
            print(
                f"score total={score.total} classification={score.classification} "
                f"fit={score.fit} complexity={score.complexity} "
                f"automation={score.automation} buying={score.buying} "
                f"scored_at={score.scored_at}"
            )
        else:
            print("score none")
        signals = repository.signals_for(business.id)
        counts = {"VERIFIED": 0, "INFERRED": 0, "UNKNOWN": 0}
        for signal in signals:
            counts[str(signal.confidence)] = counts.get(str(signal.confidence), 0) + 1
        print(
            f"signals={len(signals)} verified={counts['VERIFIED']} "
            f"inferred={counts['INFERRED']} unknown={counts['UNKNOWN']}"
        )
        print(f"locations={len(repository.locations_for(business.id))}")
        opportunity = repository.opportunity_for(business.id)
        if opportunity:
            print(
                f"analysis type={opportunity.analysis_type} "
                f"package={opportunity.recommended_package} "
                f"price_usd={opportunity.package_price_usd} "
                f"pains={len(opportunity.pain_points)} "
                f"opportunities={len(opportunity.opportunities)} "
                f"confidence={opportunity.confidence}"
            )
    finally:
        database.close()
    return 0


def _cmd_export(args: argparse.Namespace, settings: Settings) -> int:
    database, repository = _open_repository(settings)
    try:
        rows = build_lead_rows(repository)
    finally:
        database.close()
    export_dir = Path(settings.export_dir)
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    paths: list[Path] = []
    if args.format in ("csv", "both"):
        paths.append(export_csv(rows, export_dir / f"leads_{stamp}.csv"))
    if args.format in ("json", "both"):
        paths.append(export_json(rows, export_dir / f"leads_{stamp}.json"))
    for path in paths:
        print(f"exported rows={len(rows)} path={path}")
    return 0


def _cmd_packages(args: argparse.Namespace, settings: Settings) -> int:
    config = load_packages(settings.packages_file or None)
    packages = sorted(
        config.get("packages", []), key=lambda p: int(p.get("priority", 0)), reverse=True
    )
    values = config.get("value_estimates", {})
    for package in packages:
        estimate = values.get(package.get("id"), {})
        print(
            f"{package.get('name')} price_usd={package.get('price_usd')} "
            f"monthly_usd={estimate.get('monthly_usd', 0)} "
            f"annual_usd={estimate.get('annual_usd', 0)}"
        )
    print(f"currency={config.get('currency', 'USD')}")
    return 0


__all__ = ["main"]
