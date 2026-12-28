"""Partner text review and later practice for INIT-2026-0036, START_1_5_RETURNS v0.3 § Language.

The caller supplies a resolved exchange and current access check. No storage,
identity generation, provider selection or partner tools are registered here.
"""
from dataclasses import dataclass
from typing import Callable, Mapping


@dataclass(frozen=True)
class Turn:
    turn_id: str
    speaker: str
    text: str


@dataclass(frozen=True)
class Exchange:
    installation: str
    environment: str
    language: str
    local_id: str
    exchange_id: str
    operation_id: str
    conversation_id: str
    partner: str
    turns: tuple[Turn, ...]
    work_id: str | None = None

    def __post_init__(self):
        if not _text(self.exchange_id):
            raise ValueError("Missing exchange ID")
        validate_selection(self.installation, self.environment, self.language, self.local_id,
                           self.operation_id, self.conversation_id, self.partner, self.turns)


def validate_selection(installation, environment, language, local_id, operation_id,
                       conversation_id, partner, turns):
    """Validate attributed text before assigning an exchange ID. No review or permission is implied."""
    if language not in ("german", "portuguese") or partner not in ("cos", "mc"):
        raise ValueError("Unsupported tutor or partner")
    if not isinstance(turns, tuple) or not all(isinstance(t, Turn) for t in turns):
        raise ValueError("Expected immutable selected turns")
    if not all(_text(v) for v in (installation, environment, local_id,
                                  operation_id, conversation_id)):
        raise ValueError("Missing exchange provenance")
    if len({t.turn_id for t in turns}) != len(turns):
        raise ValueError("Duplicate turn")
    if not turns:
        raise ValueError("Select at least one turn")
    if any(t.speaker not in ("owner", partner) or not _text(t.text)
           or not _text(t.turn_id) for t in turns):
        raise ValueError("Invalid selected turn")


@dataclass(frozen=True)
class Correction:
    turn_id: str
    original: str
    correction: str
    explanation: str


@dataclass(frozen=True)
class TutorFeedback:
    summary: str
    strengths: tuple[str, ...]
    corrections: tuple[Correction, ...]


@dataclass(frozen=True)
class Review:
    exchange: Exchange
    feedback: TutorFeedback | None

    @property
    def status(self) -> str:
        """Report tutor availability only. Neither outcome confirms persistence."""
        return "reviewed" if self.feedback else "review unavailable"


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _lines(exchange):
    # Both routers parse speaker labels on every line. Never let pasted text
    # choose a new speaker. Keep whitespace in the original exchange.
    for turn in exchange.turns:
        for line in turn.text.splitlines():
            if line.strip():
                yield turn, line.strip()


def _feedback(exchange, result):
    data = result["feedback"]
    summary, strengths, errors = data["overall_summary"], data["strengths"], data["errors"]
    if not (_text(summary) and isinstance(strengths, list) and strengths
            and all(map(_text, strengths)) and isinstance(errors, list)):
        raise ValueError("Incomplete review")
    corrections = []
    for error in errors:
        original, corrected, explanation = (error[k] for k in ("original", "correction", "explanation"))
        if not all(map(_text, (original, corrected, explanation))):
            raise ValueError("Incomplete correction")
        # The routers quote text without turn IDs. Repeated lines, even across
        # speakers, cannot safely be attributed by choosing the first match.
        matches = [turn for turn, line in _lines(exchange) if line == original]
        if len(matches) != 1 or matches[0].speaker != "owner":
            raise ValueError("Unattributable correction")
        corrections.append(Correction(matches[0].turn_id, original, corrected, explanation))
    return TutorFeedback(summary, tuple(strengths), tuple(corrections))


def review_exchange(exchange: Exchange, *, allowed: Callable[[Exchange], bool],
                    routers: Mapping[str, Callable], model: str, after=None) -> Review | None:
    """Review only on request through the selected language's bound run_review.

    Bind allowed to the current caller and originating conversation. Denial
    suppresses the entire return. Provider failure never implies correct usage.
    """
    if allowed(exchange) is not True:
        return None
    if not any(t.speaker == "owner" for t in exchange.turns):
        raise ValueError("Select an owner turn for review")
    transcript = "\n".join(f"{'Learner' if t.speaker == 'owner' else t.speaker}: {line}"
                           for t, line in _lines(exchange))
    try:
        run_review = routers[exchange.language]
        result = run_review(transcript, exchange.partner, "Everyday conversation", model,
                            learner_name="Learner")
    except Exception:
        # Provider exceptions can contain raw transcript or response fragments.
        feedback = None
    else:
        try:
            feedback = _feedback(exchange, result)
        except (KeyError, TypeError, ValueError):
            feedback = None
    return Review(exchange, feedback) if (after or allowed)(exchange) is True else None


# Only the question crosses into the later conversation. No interpolation
# of transcript, tutor suggestions, or corrected wording.
QUESTIONS = {
    ("german", "delivery"): "Welche Nachteile würden Sie für eine schnellere Lieferung akzeptieren?",
    ("german", "supplier"): "Was ist Ihnen bei der Auswahl eines Anbieters wichtig?",
    ("german", "meeting"): "Wie würden Sie einen anderen Termin vorschlagen?",
    ("portuguese", "meeting"): "Como você sugeriria outro horário para a reunião?",
    ("portuguese", "delivery"): "O que faria se a encomenda chegasse tarde?",
    ("portuguese", "supplier"): "Que fatores devemos considerar antes de escolher o fornecedor?",
}
