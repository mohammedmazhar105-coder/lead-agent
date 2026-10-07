"""Claim grounding: keep only claims traceable to recorded evidence.

A claim is grounded when it references a known signal key or shares a
substantive word (>= 6 characters) with recorded evidence text. Ungrounded
claims are never presented as findings - they are reported separately.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

_MIN_TOKEN_LEN = 6
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _token_list(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def _tokens(text: str) -> set[str]:
    return set(_token_list(text))


def ground_claims(
    claims: Sequence[str],
    *,
    signal_keys: Iterable[str],
    evidence: Iterable[str],
) -> tuple[list[str], list[str]]:
    """Split claims into ``(grounded, ungrounded)`` against recorded evidence."""
    keys = [" ".join(_token_list(key)) for key in signal_keys]
    evidence_tokens = {
        token
        for text in evidence
        for token in _tokens(text)
        if len(token) >= _MIN_TOKEN_LEN
    }

    grounded: list[str] = []
    ungrounded: list[str] = []
    for claim in claims:
        normalized = " ".join(_token_list(claim))
        key_hit = any(key and key in normalized for key in keys)
        token_hit = bool(_tokens(claim) & evidence_tokens)
        if key_hit or token_hit:
            grounded.append(claim)
        else:
            ungrounded.append(claim)
    return grounded, ungrounded


__all__ = ["ground_claims"]
