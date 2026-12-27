"""Your own questions: a strategy's checklist, and the ones asked on every trade.

An answer is kept with its trade as a number under the question's id, so renaming a question (or one of its answers)
never loses one: Yes / No are 1 / 0, a rating is 1 to 5, and a choice is its place in the list, from 1."""
from __future__ import annotations

from dataclasses import dataclass, field

KINDS = {"yesno": "Yes / No", "rating": "Rating, 1 to 5", "choice": "Choose one answer"}
NOT_ANSWERED = "Not answered"


@dataclass
class Question:
    text: str = ""
    kind: str = "yesno"  # a key of KINDS
    options: list[str] = field(default_factory=list)  # the answers of a "choice"
    strategy_id: int | None = None  # whose checklist it is on; None = asked on every trade
    active: bool = True
    id: int | None = None

    @property
    def key(self) -> str:
        """Its name in Trade.checklist."""
        return str(self.id)

    @property
    def buttons(self) -> list[tuple[str, int]]:
        """Its answers: (label, the number saved)."""
        if self.kind == "yesno":
            return [("Yes", 1), ("No", 0)]
        if self.kind == "rating":
            return [(str(n), n) for n in range(1, 6)]
        return [(label, n) for n, label in enumerate(self.options, start=1)]

    def answer_text(self, value: int | None) -> str:
        if value is None:
            return NOT_ANSWERED
        return f"{value}/5" if self.kind == "rating" else dict((v, label) for label, v in self.buttons).get(value, str(value))


def asked(questions: list[Question], strategy_id: int | None, answers: dict[str, int]) -> list[Question]:
    """The questions asked on a trade: the ones on every trade, then its strategy's checklist. An archived one only when
    the trade has an answer to it."""
    return [q for q in questions if q.strategy_id in (None, strategy_id) and (q.active or q.key in answers)]


def answered_lines(questions: list[Question], answers: dict[str, int]) -> list[str]:
    """Every answer a trade has, as short phrases in question order: 'Clean on the 4-hour?  4/5'."""
    return [f"{q.text}  {q.answer_text(answers[q.key])}" for q in questions if q.key in answers]
