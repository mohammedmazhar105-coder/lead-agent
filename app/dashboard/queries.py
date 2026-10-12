"""Dashboard read-only SQL.

All statements are parameterized. Read queries live here (rather than in the
engine's ``Repository``) so the dashboard stays additive; writes always go
through the existing engine services.
"""

from __future__ import annotations

import sqlite3
from typing import Any

# One row per business: its most recent score and opportunity.
_LATEST_SCORE = "SELECT business_id, MAX(id) AS mid FROM lead_scores GROUP BY business_id"
_LATEST_OPP = "SELECT business_id, MAX(id) AS mid FROM opportunities GROUP BY business_id"

_SORT_SQL = {
    "score_desc": "s.total DESC NULLS LAST, b.id ASC",
    "score_asc": "s.total ASC NULLS LAST, b.id ASC",
    "name": "b.name COLLATE NOCASE ASC, b.id ASC",
    "recent": "b.updated_at DESC, b.id DESC",
    "id": "b.id ASC",
}
DEFAULT_SORT = "id"
MAX_PAGE_SIZE = 200


def scalar(
    connection: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()
) -> int:
    row = connection.execute(sql, params).fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def rows(
    connection: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()
) -> list[dict[str, Any]]:
    return [dict(row) for row in connection.execute(sql, params).fetchall()]


def counts(connection: sqlite3.Connection) -> dict[str, int]:
    return {
        "businesses": scalar(connection, "SELECT COUNT(*) FROM businesses"),
        "with_website": scalar(
            connection, "SELECT COUNT(*) FROM businesses WHERE website != ''"
        ),
        "scored": scalar(connection, "SELECT COUNT(DISTINCT business_id) FROM lead_scores"),
        "analyzed": scalar(
            connection, "SELECT COUNT(DISTINCT business_id) FROM opportunities"
        ),
        "researched": scalar(
            connection,
            "SELECT COUNT(DISTINCT business_id) FROM research_outcomes "
            "WHERE outcome = 'success'",
        ),
        "research_attempts": scalar(connection, "SELECT COUNT(*) FROM research_outcomes"),
        "signals": scalar(connection, "SELECT COUNT(*) FROM signals"),
        "locations": scalar(connection, "SELECT COUNT(*) FROM locations"),
        "sources": scalar(connection, "SELECT COUNT(*) FROM sources"),
    }


def classification_distribution(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    sql = f"""
        SELECT s.classification AS classification, COUNT(*) AS count
        FROM lead_scores s
        JOIN ({_LATEST_SCORE}) t ON t.mid = s.id
        GROUP BY s.classification
    """
    return rows(connection, sql)


def signals_by_confidence(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    return rows(
        connection,
        "SELECT confidence, COUNT(*) AS count FROM signals GROUP BY confidence",
    )


def research_by_outcome(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    return rows(
        connection,
        "SELECT outcome, COUNT(*) AS count FROM research_outcomes GROUP BY outcome",
    )


def _distribution(
    connection: sqlite3.Connection, column: str, limit: int
) -> list[dict[str, Any]]:
    # ``column`` is an internal constant, never user input.
    sql = (
        f"SELECT {column} AS value, COUNT(*) AS count FROM businesses "
        f"WHERE {column} != '' GROUP BY {column} "
        f"ORDER BY count DESC, {column} COLLATE NOCASE LIMIT ?"
    )
    return rows(connection, sql, (limit,))


def category_distribution(
    connection: sqlite3.Connection, limit: int = 12
) -> list[dict[str, Any]]:
    return _distribution(connection, "category", limit)


def country_distribution(
    connection: sqlite3.Connection, limit: int = 12
) -> list[dict[str, Any]]:
    return _distribution(connection, "country", limit)


def distinct_values(connection: sqlite3.Connection, column: str) -> list[str]:
    if column not in {"category", "country", "city", "region"}:
        raise ValueError(f"unsupported column: {column!r}")
    result = rows(
        connection,
        f"SELECT DISTINCT {column} AS value FROM businesses "
        f"WHERE {column} != '' ORDER BY {column} COLLATE NOCASE",
    )
    return [str(row["value"]) for row in result]


def list_businesses(
    connection: sqlite3.Connection,
    *,
    q: str = "",
    classification: str = "",
    country: str = "",
    category: str = "",
    has_website: str = "",
    scored: str = "",
    sort: str = DEFAULT_SORT,
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    """Return ``(items, total)`` for the prospect explorer, joined and paginated."""
    where: list[str] = []
    params: list[Any] = []
    if q:
        like = f"%{q}%"
        where.append(
            "(b.name LIKE ? OR b.website LIKE ? OR b.city LIKE ? OR b.address LIKE ?)"
        )
        params.extend([like, like, like, like])
    if classification:
        where.append("s.classification = ?")
        params.append(classification)
    if country:
        where.append("UPPER(b.country) = ?")
        params.append(country.upper())
    if category:
        where.append("b.category = ?")
        params.append(category)
    if has_website == "true":
        where.append("b.website != ''")
    elif has_website == "false":
        where.append("b.website = ''")
    if scored == "true":
        where.append("s.id IS NOT NULL")
    elif scored == "false":
        where.append("s.id IS NULL")

    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    order_sql = _SORT_SQL.get(sort, _SORT_SQL[DEFAULT_SORT])
    page = max(1, page)
    page_size = max(1, min(MAX_PAGE_SIZE, page_size))
    offset = (page - 1) * page_size

    base_from = f"""
        FROM businesses b
        LEFT JOIN ({_LATEST_SCORE}) ls ON ls.business_id = b.id
        LEFT JOIN lead_scores s ON s.id = ls.mid
        LEFT JOIN ({_LATEST_OPP}) lo ON lo.business_id = b.id
        LEFT JOIN opportunities o ON o.id = lo.mid
    """
    total = scalar(connection, f"SELECT COUNT(*) {base_from} {where_sql}", tuple(params))
    select_sql = f"""
        SELECT b.id, b.name, b.category, b.city, b.region, b.country,
               b.website, b.phone, b.address, b.source, b.created_at, b.updated_at,
               s.total AS score_total, s.classification AS score_classification,
               s.fit, s.complexity, s.automation, s.buying, s.scored_at,
               (SELECT COUNT(*) FROM signals sg WHERE sg.business_id = b.id)
                   AS signal_count,
               (SELECT COUNT(*) FROM locations l WHERE l.business_id = b.id)
                   AS location_count,
               (SELECT COUNT(*) FROM research_outcomes ro WHERE ro.business_id = b.id)
                   AS research_count,
               o.recommended_package AS package,
               o.analysis_type AS analysis_type,
               o.confidence AS analysis_confidence
        {base_from} {where_sql}
        ORDER BY {order_sql}
        LIMIT ? OFFSET ?
    """
    items = rows(connection, select_sql, tuple(params) + (page_size, offset))
    return items, total


__all__ = [
    "DEFAULT_SORT",
    "MAX_PAGE_SIZE",
    "category_distribution",
    "classification_distribution",
    "counts",
    "country_distribution",
    "distinct_values",
    "list_businesses",
    "research_by_outcome",
    "scalar",
    "signals_by_confidence",
]
