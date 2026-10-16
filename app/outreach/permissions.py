"""Permission-evidence validation for outreach (grounded, reviewable consent).

A marketing send is only allowed when a matching permission record exists. A
record is only meaningful when it rests on reviewable evidence: a recognized
basis (enforced by the ``PermissionBasis`` enum) plus a non-trivial evidence
reference, its source, and the operator who recorded it. This module holds the
evidence-quality check; the send-time enforcement itself lives in
``app.outreach.service``.
"""

from __future__ import annotations

# A bare "yes"/"ok" is not evidence. Require something substantial enough that a
# reviewer can find and check the original record.
MIN_EVIDENCE_CHARS = 12


def permission_evidence_problem(
    *,
    evidence: str,
    evidence_source: str,
    recorded_by: str,
    email: str,
) -> str | None:
    """Return a human-readable problem with the evidence, or ``None`` if valid.

    Fails closed: any missing or too-thin field yields a problem string. A bare
    email address is explicitly rejected as evidence -- a public address is not
    proof that the recipient agreed to be contacted.
    """
    text = evidence.strip()
    if len(text) < MIN_EVIDENCE_CHARS:
        return f"evidence must be at least {MIN_EVIDENCE_CHARS} characters"
    if text.lower() == email.strip().lower():
        return "evidence cannot be the recipient address alone"
    if not evidence_source.strip():
        return "evidence source is required"
    if not recorded_by.strip():
        return "the operator recording permission is required"
    return None


__all__ = ["MIN_EVIDENCE_CHARS", "permission_evidence_problem"]
