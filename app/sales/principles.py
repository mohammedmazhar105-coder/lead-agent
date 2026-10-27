"""Controlled catalog of psychology-aware sales principles.

Principles are a *strategy-selection* layer, never a bag of buzzwords. Each
principle may be selected only when the recorded evidence (or an explicit,
documented configuration limitation) justifies it; otherwise it is omitted.
Nothing here fabricates scarcity, social proof, urgency or credentials, and
nothing here is ever inserted as a literal sales phrase.

Selection is deterministic and auditable: :func:`select_principles` returns the
chosen principles with a short, non-chain-of-thought rationale so an operator
can see exactly why each was picked. The heavy lifting (evidence, grounding)
stays in :mod:`app.sales.strategy`.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Principle:
    """One supported psychological principle with its honest description."""

    key: str
    name: str
    intent: str
    # ``guarded`` principles may only be used when the corresponding real,
    # documented condition is present. Their absence is the safe default.
    guarded: bool = False


PRINCIPLES: tuple[Principle, ...] = (
    Principle(
        key="halo_effect",
        name="Halo Effect",
        intent=(
            "Lead with one genuine, relevant OppleAI strength so a positive "
            "first impression is grounded in a real capability."
        ),
    ),
    Principle(
        key="authority",
        name="Authority and signaling",
        intent=(
            "Show verifiable expertise or a working demonstration instead of "
            "asserted credibility."
        ),
    ),
    Principle(
        key="loss_aversion",
        name="Loss aversion",
        intent=(
            "Describe a plausible operational cost only when the underlying "
            "risk is supported by recorded evidence."
        ),
    ),
    Principle(
        key="scarcity",
        name="Scarcity and urgency",
        intent=(
            "Reference a real, currently valid limitation or deadline; omitted "
            "entirely when none is documented."
        ),
        guarded=True,
    ),
    Principle(
        key="curiosity",
        name="Curiosity",
        intent=(
            "Offer one specific, useful idea that makes replying worthwhile, "
            "without mystery or clickbait."
        ),
    ),
    Principle(
        key="cognitive_fluency",
        name="Cognitive fluency",
        intent="Keep the language plain, short and easy to grasp at a glance.",
    ),
    Principle(
        key="framing",
        name="Framing",
        intent=(
            "Tie the proposal to a relevant operational outcome the prospect "
            "already cares about."
        ),
    ),
    Principle(
        key="social_proof",
        name="Social proof",
        intent=(
            "Use only authentic, authorized, verifiable proof; never simulate "
            "popularity."
        ),
        guarded=True,
    ),
    Principle(
        key="commitment_autonomy",
        name="Commitment and autonomy",
        intent=(
            "Invite a small voluntary next step and make declining easy."
        ),
    ),
)

_BY_KEY: dict[str, Principle] = {p.key: p for p in PRINCIPLES}


def get_principle(key: str) -> Principle | None:
    """Return the catalog entry for ``key`` (or ``None``)."""
    return _BY_KEY.get(key)


@dataclass(frozen=True)
class Selection:
    """A chosen principle with its concise, auditable rationale."""

    key: str
    name: str
    rationale: str


@dataclass(frozen=True)
class PrincipleInputs:
    """The facts selection is allowed to reason about.

    Everything here is already evidence-grounded by the caller; ``scarcity``
    and ``social_proof`` are only ever true when a real, documented condition
    exists (never inferred from the prospect's silence).
    """

    has_observation: bool = False
    has_impact: bool = False
    # Real, currently valid limitation/deadline recorded in configuration or
    # business data (never invented).
    documented_scarcity: str = ""
    # Authentic, authorized, verifiable proof supplied by the operator/config.
    authorized_social_proof: str = ""
    has_capability_evidence: bool = False
    decision_maker_named: bool = False


def select_principles(inputs: PrincipleInputs) -> tuple[Selection, ...]:
    """Choose the principles appropriate to ``inputs``, most useful first.

    The selection is deliberately conservative:

    * ``cognitive_fluency`` and ``commitment_autonomy`` are always appropriate
      for a short, respectful message;
    * ``curiosity`` and ``framing`` need a real observation/capability to hang
      on;
    * ``halo_effect`` and ``authority`` need a genuine, evidence-backed
      capability;
    * ``loss_aversion`` requires a supported impact (never an invented loss);
    * ``scarcity`` and ``social_proof`` are guarded and only appear when a
      real documented condition exists.
    """
    chosen: list[Selection] = []

    chosen.append(
        Selection(
            key="cognitive_fluency",
            name=_BY_KEY["cognitive_fluency"].name,
            rationale="A short, plain message is easier to act on than a long one.",
        )
    )
    chosen.append(
        Selection(
            key="commitment_autonomy",
            name=_BY_KEY["commitment_autonomy"].name,
            rationale="A small, voluntary next step respects the recipient's choice.",
        )
    )

    if inputs.has_observation:
        chosen.append(
            Selection(
                key="curiosity",
                name=_BY_KEY["curiosity"].name,
                rationale="A concrete, useful idea gives the recipient a reason to reply.",
            )
        )

    if inputs.has_capability_evidence:
        chosen.append(
            Selection(
                key="halo_effect",
                name=_BY_KEY["halo_effect"].name,
                rationale="One real OppleAI capability is relevant to this prospect.",
            )
        )
        chosen.append(
            Selection(
                key="authority",
                name=_BY_KEY["authority"].name,
                rationale="The claim rests on a demonstration, not an assertion.",
            )
        )

    if inputs.has_impact:
        chosen.append(
            Selection(
                key="loss_aversion",
                name=_BY_KEY["loss_aversion"].name,
                rationale="A supported operational cost is worth naming carefully.",
            )
        )
        chosen.append(
            Selection(
                key="framing",
                name=_BY_KEY["framing"].name,
                rationale="The outcome connects to how the business actually runs.",
            )
        )

    if inputs.documented_scarcity.strip():
        chosen.append(
            Selection(
                key="scarcity",
                name=_BY_KEY["scarcity"].name,
                rationale="A real, documented limitation is currently in force.",
            )
        )

    if inputs.authorized_social_proof.strip():
        chosen.append(
            Selection(
                key="social_proof",
                name=_BY_KEY["social_proof"].name,
                rationale="Authentic, authorized proof was supplied for this campaign.",
            )
        )

    return tuple(chosen)


__all__ = [
    "PRINCIPLES",
    "Principle",
    "PrincipleInputs",
    "Selection",
    "get_principle",
    "select_principles",
]
