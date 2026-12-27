"""The Assistant on the Review tab: answers questions about your own trades, typed in your own words.

There is no AI here and nothing leaves this PC. A question is read in three parts, and the parts combine freely:

  which trades   time (today, last week, in November, since 3 Dec, on Fridays, in the morning, after 2pm), symbol
                 (MGC, "gold"), long / short, account, strategy, session, wins / losses / break-even, how it ended
                 (stopped out, hit target, closed by hand), rules followed or broken, mistakes and other tags,
                 partials, screenshots, reduced risk, flagged for review, open trades
  what to work out  P/L, win rate, how many, average R, average win / loss, expectancy, profit factor, risk, planned
                 RR, rating, how long trades were held
  how to show it  a list of trades (biggest, best, worst, last N), a total, a split ("by symbol", "which weekday"),
                 the best or worst day / week / month / weekday / hour / session / symbol / strategy / account, a
                 comparison when two of one kind are named ("gold vs nasdaq", "fridays or mondays"), streaks

Every answer says how the question was read ("Read as: …"), so a misreading shows at once, and a word that meant
nothing is named rather than guessed at. The numbers come from stats.py, the same as the Stats tab.

answer(question, journal) is all the panel calls; nothing here draws anything or writes to the journal.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta

from config import EXIT_OUTCOMES, SESSIONS, direction, fmt_hour, is_mistake, money
from db import Account, Tag, Trade
from stats import NO_STRATEGY, OTHER_STRATEGY, report_numbers, summarize

TRADE_LINK = "trade:"
MAX_LISTED = 20

MONTHS = {m: n for n, names in enumerate(
    [("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",), ("jun", "june"),
     ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
     ("dec", "december")], 1) for m in names}
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
WEEKDAY_WORDS = {w: i for i, day in enumerate(WEEKDAYS)
                 for w in (day, day + "s", day[:3], day[:3] + "s")} | {"tues": 1, "thur": 3, "thurs": 3}
NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
                "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20}
PARTS_OF_DAY = {"morning": (5 * 60, 12 * 60), "afternoon": (12 * 60, 17 * 60), "evening": (17 * 60, 22 * 60),
                "night": (22 * 60, 5 * 60), "overnight": (22 * 60, 5 * 60), "lunch": (11 * 60 + 30, 13 * 60 + 30)}
# Everyday names for futures, as the roots they cover. A name only counts when the journal has one of its symbols.
SYMBOL_NAMES = {
    "gold": ("MGC", "GC"), "silver": ("SIL", "SI"), "nasdaq": ("MNQ", "NQ"), "nas": ("MNQ", "NQ"),
    "nq": ("MNQ", "NQ"), "s&p": ("MES", "ES"), "sp": ("MES", "ES"), "spx": ("MES", "ES"), "es": ("MES", "ES"),
    "dow": ("MYM", "YM"), "russell": ("M2K", "RTY"), "oil": ("MCL", "CL"), "crude": ("MCL", "CL"),
    "gas": ("NG", "MNG"), "bitcoin": ("MBT", "BTC"), "btc": ("MBT", "BTC"), "ether": ("MET", "ETH"),
    "euro": ("M6E", "6E"), "yen": ("6J",), "pound": ("M6B", "6B"), "bonds": ("ZB", "ZN", "UB"),
}
# Words that carry no meaning of their own here. Anything else that nothing used is named in the answer.
FILLER = set("""
a about after all also am an and any are as at be been before being between by can could day did do does doing done
during each ever every for from get give got had has have how i if in into is it its just let list me mine more most my
not of on or our out over please show so tell than that the their them then there these they this those through to
trade trades trading up us was we were what when where which who whole will with would you your yours
""".split()) | {"i'm", "ive", "i've", "whats", "what's", "im", "id", "i'd", "dont", "don't", "didnt", "didn't", "do", "much",
                "many", "number", "see", "look", "find", "give", "made", "make", "making", "lose", "lost", "losing",
                "win", "won", "winning", "money", "time", "times", "keep", "always", "usually", "often", "been",
                "far", "so", "overall", "total", "ever", "all", "since", "until", "till", "ago", "past", "recent",
                "recently", "latest", "last", "this", "today", "yesterday", "week", "weeks", "month", "months",
                "year", "years", "days", "per", "by", "vs", "versus", "compared", "compare", "comparison", "against",
                "split", "broken", "down", "breakdown", "each", "between", "or", "than", "better", "worse", "good",
                "bad", "trades", "trade", "ones", "one", "were", "is", "it", "them", "had", "any", "did", "get",
                "got", "where", "do", "go", "went", "doing", "perform", "performance", "performed", "results",
                "result", "stats", "statistics", "numbers", "on", "in", "at", "with", "without", "no", "makes",
                "earns", "earn", "pays", "pay", "works", "work", "worked", "taken", "take", "took", "placed", "average", "avg",
                "mean", "happened", "happen", "anything", "stuff", "currently", "current", "now", "doing", "done",
                "me", "mine", "myself", "guys", "tell", "please", "thanks", "thank", "hey", "hi", "can", "could"}
# Words that turn the filter after them around ("not on fridays", "didn't hit my target", "without a mistake"). They are
# never filler: one that nothing used is named in the answer, so a question is never answered the opposite way round.
NEGATORS = {"not", "no", "never", "without", "except", "excluding", "didn't", "didnt", "don't", "dont", "doesn't",
            "doesnt", "wasn't", "wasnt", "weren't", "werent", "isn't", "isnt", "aren't", "arent", "haven't", "havent",
            "hadn't", "hadnt", "ignoring", "minus", "apart", "aside"}
# Words that may stand between a negator and what it turns around ("didn't get stopped out", "without a mistake",
# "not counting the FOMO trades", "apart from my revenge trades").
NEG_GAP = {"i", "a", "an", "the", "my", "any", "get", "got", "getting", "take", "took", "taking", "have", "had", "use",
           "used", "be", "been", "being", "was", "were", "is", "are", "it", "they", "them", "on", "in", "at", "during",
           "for", "with", "from", "trade", "trading", "traded", "do", "did", "does", "ever", "even", "really",
           "counting", "including"}
# "Never" turns a filter around only where it says which trades ("trades where I never got stopped out"): "I never
# trade on Fridays, right?" is a statement to check, so Fridays are shown and "never" is named as not used.
NEVER_AFTER = {"where", "when", "that", "which", "trades", "trade", "times", "days", "if"}
# Said at the start, these are a way of speaking, not a negation ("not sure, show my worst trades", "no idea, …").
INTERJECTIONS = {"sure", "idea", "worries", "problem", "mind", "thanks", "rush", "matter", "bother"}
# Words that place a time against another ("since", "before", "2 weeks ago", "last friday"): named when nothing
# used them.
RELATIVE = {"since", "until", "till", "ago", "past", "before", "after", "between", "last"}
# The sizes of a time ("month", "weeks"): one that no time or split took ("at the start of the month") is named, so
# the answer never quietly covers all time.
TIME_UNITS = {"day", "days", "week", "weeks", "month", "months", "year", "years"}
FILLER -= NEGATORS | RELATIVE | TIME_UNITS
# Words with a meaning of their own here. The first word of a tag ("Closed trade for no reason", "Held too long") only
# stands for the tag when it isn't one of these: the tag's whole name still finds it.
OWN_MEANING = {"closed", "close", "closing", "long", "longs", "short", "shorts", "held", "hold", "holding", "open",
               "early", "late", "stop", "stopped", "target", "exit", "exited", "exits", "cut", "partial", "partials",
               "risk", "size", "rules", "plan", "loss", "losses", "win", "wins", "best", "worst", "morning", "news"}
# The forms of a tag's first word that still say the tag ("holding too long" is "Held too long"), and the words that
# may stand after it ("held trades too long", "moved my stop loss").
VERB_FORMS = {form: forms for forms in (
    {"held", "hold", "holding", "holds"}, {"moved", "move", "moving", "moves"}, {"exited", "exit", "exiting", "exits"},
    {"chased", "chase", "chasing", "chases"}, {"closed", "close", "closing", "closes"},
    {"oversized", "oversize", "oversizing"}) for form in forms}
TAG_GAP = {"trades", "trade", "it", "them", "my", "the", "a", "positions", "position", "winners", "losers", "way",
           "on", "onto", "to", "out", "in", "these", "those"}
# A tag's small words, which may be left out when it is said ("closed for no reason" is "Closed trade for no reason").
TAG_WEAK = {"trade", "trades", "a", "an", "the", "my", "for", "of", "to", "on", "in", "it", "with", "at"}
# Between a tag's words any few words may stand ("held them for a bit too long", "exited a winner too early"), but not
# one that starts another part of the question ("held … and closed …", "… vs …") or turns it around.
TAG_BREAKS = {"and", "but", "when", "where", "while", "if", "because", "then", "vs", "versus", "or", "compared",
              "compare", "against", "than", "not", "never", "without", "except", "didn't", "didnt", "don't", "dont"}
TAG_SKIP_MAX, TAG_SKIP_EACH, TAG_SKIP_OWN = 6, 4, 2     # words skipped in all, between two of its words, with a meaning
# Words that only say how ("a bit", "way", "early"): taken with the tag. Words that say which trades ("a loser", "my
# gold trades", "longs") are left for the rest of the question to read.
TAG_SMALL = {"bit", "little", "lot", "way", "really", "very", "much", "far", "kind", "sort", "again", "early", "late",
             "just", "all", "one", "ones", "this", "that", "these", "those", "some", "of", "for", "on", "onto", "to",
             "out", "in", "up", "off", "it", "them", "my", "the", "a", "an", "i", "was", "were", "had", "have", "be",
             "been", "so", "too", "even", "still", "probably", "maybe"}
TAG_NOUNS = {"trade", "trades", "position", "positions"}
TAG_LEAVE = {"trade", "trades", "winner", "winners", "loser", "losers", "winning", "losing", "win", "wins", "loss",
             "losses", "won", "lost", "long", "longs", "short", "shorts"}
# How a trade ended, as a verb and what it acts on ("hit my stop", "reached the target", "closed it by hand").
HIT_VERBS = {"hit", "hits", "hitting", "reach", "reached", "reaches", "reaching", "touched", "touch", "touches"}
STOP_NOUNS = {"stop", "stops", "stop-loss", "stop-losses", "sl"}
TARGET_NOUNS = {"target", "targets", "take-profit", "take-profits", "tp", "tps"}
CLOSE_VERBS = {"closed", "close", "closing", "closes", "exited", "exit", "exiting", "exits"}
MANUAL_WAYS = {"manually", "early", "hand", "myself"}
# A tag's word of two joined ("Moved stop loss") said as its usual short forms ("moved my stop", "moved stops").
SAID_AS = {"stop-loss": STOP_NOUNS, "stop-losses": STOP_NOUNS, "take-profit": TARGET_NOUNS,
           "take-profits": TARGET_NOUNS}
# Words that ask how big a stop is ("how big is my average stop loss", "my usual stop", "stop size"): the size of a
# stop is the risk taken to it, never a losing trade or the best trades.
STOP_SIZE_BEFORE = {"average", "avg", "mean", "typical", "usual", "normal", "big", "large", "wide", "far", "tight"}
STOP_SIZE_AFTER = {"size", "sizes", "distance", "width"}
# "My biggest stop loss", "my 3 tightest stops": the trades with the most or least risk, listed.
STOP_SIZE_MOST = {"biggest": True, "largest": True, "widest": True, "smallest": False, "tightest": False}
STOP_SIZE_LINKS = {"my", "the", "is", "are", "was", "were", "of", "a", "your", "how", "usually", "normally"}
# "The first friday of november", "the 2nd monday of the month", "the last friday in november".
WEEKDAY_ORDINALS = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4,
                    "fifth": 5, "5th": 5, "last": -1, "final": -1}
# Days of the month in words ("on the first", "since the third", "the twenty-first of november").
_ONES = ["first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth"]
DAY_ORDINALS = {w: n for n, w in enumerate(
    _ONES + ["tenth", "eleventh", "twelfth", "thirteenth", "fourteenth", "fifteenth", "sixteenth", "seventeenth",
             "eighteenth", "nineteenth", "twentieth"] + [f"twenty-{x}" for x in _ONES] + ["thirtieth", "thirty-first"],
    1)}
# The words before "the first" that make it a day ("on the first", "since the second"); "the first trade" is not one.
DAY_PREPS = {"on", "since", "from", "before", "after", "until", "till", "between", "and", "to", "through", "by"}
# Days the market is open ("the last 5 trading days"): Monday to Friday.
MARKET_DAY_WORDS = {"trading", "market", "business", "work", "working"}
# Words after "the 3rd" that make it something other than a day ("the 3rd trade", "the 2nd week").
NOT_A_DAY = {"trade", "trades", "time", "times", "hour", "hours", "week", "weeks", "month", "months", "year", "years",
             "day", "days", "session", "sessions", "one", "ones", "loss", "losses", "win", "wins", "best", "worst",
             "biggest", "largest", "most", "last", "contract", "contracts", "attempt", "entry", "entries", "of"}
# The first or last day of a time ("since the start of the month").
EDGES = {"start": "start", "beginning": "start", "begining": "start", "end": "end"}
# Words that ask for two things side by side ("gold vs nasdaq"): then two times are compared, not narrowed.
COMPARE_WORDS = {"vs", "versus", "or", "compared", "compare", "against", "than"}
# Things counted: "most losses", "fewest trades".
# A count asked with a verb ("what do I trade the most"), and what it counts by when nothing else says
COUNT_VERBS = {"trade": "symbol", "traded": "symbol", "trading": "symbol", "play": "symbol", "played": "symbol",
               "use": "strategy", "used": "strategy", "pick": "strategy", "picked": "strategy", "choose": "strategy",
               "chose": "strategy", "take": "", "took": "", "taken": ""}
COUNT_NOUNS = {"trades", "losses", "wins", "losers", "winners", "stopouts"}


@dataclass(frozen=True)
class TradeRow:
    id: int
    label: str          # "3 Dec · MGC · Long"
    pnl: float
    r: float | None
    extra: str = ""     # what the list was sorted by, when it isn't P/L or R (e.g. "2 h 10 min")
    is_open: bool = False   # not closed yet: `pnl` is only a placeholder, so show "Open" in place of a P/L


@dataclass(frozen=True)
class GroupRow:
    label: str
    trades: int
    win_rate: float | None
    net: float
    avg_r: float | None
    value: str          # the figure the question asked for, as text
    ids: tuple[int, ...]


@dataclass
class Answer:
    understood: bool
    text: str = ""
    read_as: str = ""
    trades: list[TradeRow] = field(default_factory=list)
    more: int = 0                                 # trades left off the list
    groups: list[GroupRow] = field(default_factory=list)
    group_title: str = ""
    measure_name: str = ""                        # the figure asked for, for a split's or comparison's column
    notes: list[str] = field(default_factory=list)


@dataclass
class Journal:
    """What the Assistant reads. `trades` includes open ones (only a question about open trades shows them)."""
    trades: list[Trade]
    tags: dict[int, Tag]
    accounts: list[Account]
    strategies: list[str]
    today: date


# ---- reading the question ----------------------------------------------------------------------------------------

@dataclass
class _Filter:
    kind: str                       # what sort of filter: two of one kind make a comparison
    label: str
    test: Callable[[Trade], bool]
    pos: int = 0                    # where in the question it was said (a comparison keeps that order)
    span: tuple[date, date] | None = None   # a time filter's first and last day
    unit: str = ""                  # a time filter's size: "day", "month", "year", …
    implied: bool = False           # its year was not said ("in march"): another time said ("last year") can move it


@dataclass
class _Query:
    filters: list[_Filter] = field(default_factory=list)
    measure: str = ""               # "net", "win_rate", "count", "avg_r", …
    measures: list[str] = field(default_factory=list)   # every figure asked for (the first is `measure`)
    shape: str = ""                 # "list", "last", "split", "extreme", "streak", "summary"
    split: str = ""                 # what to split by: "symbol", "weekday", …
    best: bool | None = None        # extreme / list order: True best-first, False worst-first
    by_r: bool = False
    limit: int | None = None
    streak: str = ""                # "loss" / "win"
    open_too: bool = False
    word: str = ""                  # the word that asked for best / worst ("biggest", "lowest", …)
    smallest: bool = False          # "smallest loss": nearest to zero first
    group_outcome: str = ""         # "losing days": only groups whose net is below ("loss") or above ("win") zero
    unclear: list[str] = field(default_factory=list)   # what couldn't be read without a guess: the answer says so
    notes: list[str] = field(default_factory=list)     # how something was read, to show with the answer
    used: set[int] = field(default_factory=set)    # word positions that meant something
    words: list[str] = field(default_factory=list)


def _words(text: str) -> list[str]:
    text = text.lower().replace("’", "'").replace("–", "-")
    text = re.sub(r"(\d)\s+(am|pm)\b", r"\1\2", text)
    return re.findall(r"[a-z0-9&!:/.+'-]+", text)


def _clean(w: str) -> str:
    """A word without its punctuation, and without "'s" ("last month's win rate" is last month's)."""
    w = w.strip(".'?!,:")
    return w[:-2] if w.endswith("'s") and len(w) > 2 else w


# Two words that name one thing: "stop loss" is the stop, never a losing trade, and "take profit" the target, never a
# P/L. They are joined into one word before anything reads the question (and a tag's name), so no part of them can be
# taken alone.
COMPOUNDS = {("stop", "loss"): "stop-loss", ("stop", "losses"): "stop-losses", ("take", "profit"): "take-profit",
             ("take", "profits"): "take-profits", ("profit", "target"): "target", ("profit", "targets"): "targets"}


def _compound(words: list[str]) -> list[str]:
    out: list[str] = []
    for x in words:
        if out and (out[-1], x) in COMPOUNDS:
            out[-1] = COMPOUNDS[(out[-1], x)]
        else:
            out.append(x)
    return out


def _said(name: str) -> str:
    """A tag's, account's or strategy's name as its words come out of a question."""
    return " ".join(_compound([w for w in (_clean(x) for x in _words(name)) if w]))


class _Reader:
    """Walks the words, marking each one that meant something."""

    def __init__(self, question: str, j: Journal):
        self.q = _Query(words=_compound([w for w in (_clean(x) for x in _words(question)) if w]))
        self.j, self.w = j, self.q.words
        self.last = 0                   # where the latest phrase found was

    # -- helpers --
    def find(self, *phrases: str) -> int | None:
        """Position of the first of `phrases` (several words allowed) found unused, marking its words used."""
        for phrase in phrases:
            parts = phrase.split()
            for i in range(len(self.w) - len(parts) + 1):
                if self.w[i:i + len(parts)] == parts and not any(i + k in self.q.used for k in range(len(parts))):
                    self.q.used.update(range(i, i + len(parts)))
                    self.last = i
                    return i
        return None

    def has(self, *phrases: str) -> bool:
        return self.find(*phrases) is not None

    def has_at(self, i: int, word: str) -> bool:
        """Takes the word at `i` when it is `word` and unused."""
        if 0 <= i < len(self.w) and self.w[i] == word and i not in self.q.used:
            self.q.used.add(i)
            self.last = i
            return True
        return False

    def add(self, kind: str, label: str, test: Callable[[Trade], bool], pos: int | None = None,
            neg: tuple[str, Callable[[Trade], bool]] | None = None, span: tuple[date, date] | None = None,
            unit: str = "", implied: bool = False):
        """A filter said at `pos`. A negator just before it ("not", "didn't", "without") turns it around: to `neg`
        when given ("didn't follow my rules" is rules broken), else to "not …"."""
        pos = self.last if pos is None else pos
        k = pos - 1
        while k >= 0 and k not in self.q.used and self.w[k] in NEG_GAP:
            k -= 1
        if k >= 0 and k not in self.q.used and self.w[k] in NEGATORS and (self.w[k] != "never" or self.never_picks(k)):
            self.q.used.update(range(k, pos))       # "not counting the": the words between went with it
            label, test = neg or (f"not {label}", lambda t, f=test: not f(t))
            span, unit, implied = None, "", False
        self.q.filters.append(_Filter(kind, label, test, pos, span, unit, implied))

    def count_at(self, i: int) -> tuple[int | None, int]:
        """A number said at word `i` ("2", "two", "couple of", "a few"): (the number or None, the word after it)."""
        w = self.w
        n = self.number_at(i)
        if n is not None:
            return n, i + 1
        k = i + (i < len(w) and w[i] == "a")
        if k < len(w) and w[k] in ("couple", "few"):
            return (2 if w[k] == "couple" else 3), k + 1 + (k + 1 < len(w) and w[k + 1] == "of")
        return None, i

    def never_picks(self, k: int) -> bool:
        """Whether the "never" at `k` says which trades ("never hit stop loss", "where did I never follow my rules",
        "trades I never got stopped out on"), rather than being a statement to check ("I never trade on Fridays,
        right?"): a statement starts with who did it and has no word before it that asks which trades."""
        w = self.w
        return not (k and w[k - 1] in ("i", "we", "you") and not any(x in NEVER_AFTER for x in w[:k - 1]))

    def number_at(self, i: int) -> int | None:
        if 0 <= i < len(self.w):
            if self.w[i].isdigit():
                return int(self.w[i])
            return NUMBER_WORDS.get(self.w[i])
        return None

    # -- the parts --
    def read(self) -> _Query:
        self.read_whole_phrases()   # first: phrases whose words would otherwise be taken one by one
        self.read_shape_words()
        self.read_measure()
        self.read_dates()
        self.read_times_of_day()
        self.read_names()
        self.read_traits()
        self.read_split()
        self.read_tag_first_words()   # last: a tag's first word only takes a word nothing else wanted
        self.read_limit()
        self.read_ways_of_speaking()
        return self.q

    def read_ways_of_speaking(self):
        """After everything else: "not sure, …" or "no trades this week?" at the start, and the "between" of
        "difference between longs and shorts", are ways of putting a question. A negator or "between" that something
        could have used is still named."""
        w, used = self.w, self.q.used
        if len(w) > 1 and 0 not in used and 1 not in used and w[0] in ("no", "not", "never") and (
                w[1] in INTERJECTIONS or (w[0] == "no" and w[1] in ("trades", "trade"))):
            used.update({0, 1})
        kinds = [f.kind for f in self.q.filters]
        if any(kinds.count(k) > 1 for k in kinds):     # a comparison: "the difference between" only joins its sides
            for i, x in enumerate(w):
                if x in ("between", "difference", "differences") and i not in used:
                    used.add(i)

    def read_whole_phrases(self):
        """Filters said in several words, one of which means something else alone: a whole tag name ("Held too long"
        is not a hold time on long trades), how a trade ended ("hit take profit" is not a profit), reduced risk (not
        the average risk), and a trade's result ("trades that lost money" is the losses, not a P/L)."""
        j = self.j
        for tag in sorted(j.tags.values(), key=lambda t: len(t.name), reverse=True):
            name = _said(tag.name)
            if " " in name and (self.has(*_tag_names(name)) or self.find_tag_said_freely(name)):
                self.add("tag", tag.name, lambda t, i=tag.id: i in t.tag_ids)
        h = self.has
        # Reduced risk before how a trade ended: "cut my risk" is not a trade cut by hand.
        if h("reduced risk", "lower risk", "less risk", "smaller risk", "half risk", "smaller size", "half size",
             "reduced size", "reduced my risk", "reduced the risk", "lowered my risk", "lowered the risk",
             "lowered risk", "cut my risk", "cut risk", "reduce my risk", "reduce risk", "lower my risk",
             "risked less", "sized down", "reduced my size", "lowered my size", "cut my size"):
            self.add("risk", "reduced risk", lambda t: t.reduced_risk)
        if h("full risk", "normal risk", "full size", "normal size", "usual risk", "usual size", "my full risk"):
            self.add("risk", "full risk", lambda t: not t.reduced_risk)
        # How a trade ended, in any form of its verb and with a word or two between ("hit my stop loss", "reached the
        # target", "closing it manually", "my stop got hit", "the target was never hit")
        for code, verbs, nouns, alone in (
                ("sl", HIT_VERBS, STOP_NOUNS, ("stopped out", "stop outs", "stopouts", "got stopped", "stopped")),
                ("tp", HIT_VERBS, TARGET_NOUNS, ("full target",)),
                ("manual", CLOSE_VERBS, MANUAL_WAYS, ("manual exit", "manual exits", "manual close", "got out early",
                                                      "get out early", "getting out early", "cut", "manually"))):
            label = EXIT_OUTCOMES[code].lower()
            yes = (label, lambda t, c=code: t.exit_outcome == c)
            no = ("not " + label, lambda t, c=code: t.exit_outcome != c)
            while (said := self.find_verb_said(verbs, nouns)) is not None:
                # "the target was never hit" is turned around inside the phrase; a negator before it turns it again
                first, other = (no, yes) if said[1] else (yes, no)
                self.add("exit", *first, pos=said[0], neg=other)
            if h(*alone):
                self.add("exit", label, lambda t, c=code: t.exit_outcome == c)
            # "stop loss trades", "stop loss vs take profit": the stop or target said as a kind of trade
            w, used = self.w, self.q.used
            for i, x in enumerate(w):
                if i in used or code == "manual" or x not in nouns:
                    continue
                after = w[i + 1] if i + 1 < len(w) else ""
                if after in ("trades", "trade", "exits", "exit", "hits") or any(
                        0 <= k < len(w) and w[k] in COMPARE_WORDS for k in (i - 1, i + 1)):
                    used.update({i, i + 1} if after in ("trades", "trade", "exits", "exit", "hits") else {i})
                    self.last = i
                    self.add("exit", *yes, neg=no)
        self._read_results()

    def find_verb_said(self, verbs: set[str], nouns: set[str]) -> tuple[int, bool] | None:
        """A verb said with what it acts on, in either order: "hit my stop", "closed it manually", "my stop got hit",
        "the target was never hit". Up to three small words may stand between. Returns where it starts, and whether a
        negator inside it ("my stop didn't get hit") turns it around; marks the words used."""
        w, used = self.w, self.q.used
        inner = NEG_GAP | NEGATORS | TAG_GAP | {"off", "up", "all", "by", "too", "so", "very", "bit", "little"}
        for i, x in enumerate(w):
            if i in used or x not in verbs | nouns:
                continue
            want = nouns if x in verbs else verbs
            k, gap = i + 1, 0
            while k < len(w) and w[k] not in want and w[k] in inner and k not in used and gap < 3:
                k, gap = k + 1, gap + 1
            if k < len(w) and w[k] in want and k not in used and not (x in nouns and w[k] in nouns):
                between = w[i + 1:k]
                negated = any(y in NEGATORS for y in between)
                if x in verbs and negated:
                    continue        # "hit nothing but my stop": not a way of saying it
                used.update(range(i, k + 1))
                self.last = i
                return i, negated
        return None

    def find_tag_said_freely(self, name: str) -> bool:
        """A tag of several words said another way: its first word in another form, a few small words between its
        words, and its small words left out, as long as every word that says what the tag is was said, in order
        ("held trades too long", "held on too long", "holding too long", "moving my stop loss", "closed for no reason"
        for "Held too long", "Moved stop loss" and "Closed trade for no reason"). Marks the words used."""
        first, *rest = name.split()
        if not rest or sum(x not in TAG_WEAK for x in [first] + rest) < 2:
            return False        # one word of its own ("Revenge trade"): read_tag_first_words takes that, last
        forms = VERB_FORMS.get(first, {first})
        w, used = self.w, self.q.used
        for i, x in enumerate(w):
            if i in used or not (x in forms or _part_said(x, first)):
                continue
            k, took, skipped = i + 1, [i], []
            for n, part in enumerate(rest):
                later = rest[n + 1:]
                at, gap = k, []
                while at < len(w) and at not in used and not _part_said(w[at], part):
                    own = [y for y in skipped + gap + [at] if w[y] not in TAG_SMALL | TAG_NOUNS]
                    if w[at] in TAG_BREAKS or w[at] in forms or any(_part_said(w[at], p) for p in later) or \
                            len(skipped) + len(gap) >= TAG_SKIP_MAX or len(gap) >= TAG_SKIP_EACH or \
                            len(own) > TAG_SKIP_OWN:
                        break
                    gap.append(at)
                    at += 1
                if at < len(w) and at not in used and _part_said(w[at], part):
                    took.append(at)
                    skipped += gap
                    k = at + 1
                elif part not in TAG_WEAK:      # a small word of the tag may be left out ("closed for no reason")
                    break
            else:
                used.update(took)
                used.update(y for y in skipped if w[y] in TAG_SMALL | TAG_NOUNS and w[y] not in TAG_LEAVE)
                self.last = i
                return True
        return False

    def _read_results(self):
        """'trades that lost money', 'trades where I won', 'how many trades made money', 'losing days'."""
        w, used = self.w, self.q.used
        joins = {"that", "which", "where", "when", "i", "i've", "ive", "have", "has", "had", "were", "was", "we", "got",
                 "just"} | NEGATORS
        for i, x in enumerate(w):
            if i in used or x not in ("trades", "trade", "times", "where", "when", "that", "days", "day", "weeks",
                                      "week", "months", "month"):
                continue
            # "how many trades did I lose", "how many days did I make money": after a noun, "did I" asks which
            asked = x not in ("where", "when", "that")
            k = i + 1
            while k < len(w) and k not in used and (w[k] in joins or (w[k] in ("did", "do", "does") and (
                    asked or (k + 1 < len(w) and w[k + 1] in NEGATORS)))):
                k += 1
            if k >= len(w) or k in used:
                continue
            money_after = k + 1 < len(w) and w[k + 1] in ("money", "profit")
            after = w[k + 1 + money_after] if k + 1 + money_after < len(w) else ""
            if after in ("most", "more", "the", "rate", "rates", "%", "percentage", "streak", "streaks"):
                continue        # "where do I lose the most" is a ranking; "trade win rate" a figure
            if w[k] in ("lost", "lose", "loses"):
                result = "loss"
            elif w[k] in ("won", "win", "wins") or (w[k] in ("made", "make", "makes") and money_after):
                result = "win"
            else:
                continue
            if x in ("days", "day", "weeks", "week", "months", "month"):   # "days where I lost money": by its net
                self.q.group_outcome = result
                self.q.split = self.q.split or x.rstrip("s")
                used.update(k2 for k2 in range(i, k + 1 + money_after) if w[k2] not in NEGATORS)
                continue
            self.last = k
            if result == "loss":
                self.add("outcome", "losses", lambda t: t.is_loss, pos=k)
            else:
                self.add("outcome", "wins", lambda t: t.is_win, pos=k)
            used.update(k2 for k2 in range(i + 1, k + 1 + money_after) if w[k2] not in NEGATORS)

    def read_shape_words(self):
        q = self
        if q.has("losing streak", "loss streak", "losing run", "losses in a row", "loss in a row", "losing trades in a row"):
            self.q.shape, self.q.streak = "streak", "loss"
        elif q.has("winning streak", "win streak", "winning run", "wins in a row", "winning trades in a row"):
            self.q.shape, self.q.streak = "streak", "win"
        elif q.has("streak", "in a row"):
            self.q.shape, self.q.streak = "streak", "both"
        if q.has("lose the most", "lose most", "lost the most", "lost most", "lose more", "lost more", "losing the most",
                 "cost me the most", "costs me the most", "cost the most", "costs the most", "most costly", "costliest",
                 "most expensive", "hurts the most", "hurt me the most", "hurts me the most", "bleed the most",
                 "struggle the most", "struggle most", "do worst", "do the worst", "perform worst"):
            self.q.best = False
        if q.has("summary", "overview", "recap", "report", "how am i doing", "how did i do", "how have i done",
                 "how i'm doing", "how im doing", "how it going", "how is it going", "how did it go", "stats",
                 "everything", "what happened"):
            self.q.shape = self.q.shape or "summary"
        # "The London open" and "the New York open" are sessions (read with the names), and "at the open" names none:
        # only "open" on its own, or "open trades", is the trades not closed yet. "London open trades" are the trades
        # of the London open, so a session word before "open" wins even with "trades" after it.
        w = self.w
        sessions_before = {"london", "york", "ny", "asia", "asian", "tokyo", "sydney", "us", "market"}
        trade_words = ("trades", "trade", "positions", "position")
        bare = [i for i, x in enumerate(w) if x == "open" and i not in self.q.used
                and not (i and w[i - 1] in sessions_before)
                and not (i and w[i - 1] == "the" and (i + 1 >= len(w) or w[i + 1] not in trade_words))]
        if bare and self.has_at(bare[0], "open"):
            i = bare[0]
            for k in (i - 1, i + 1):        # "still open", "open trades": the words that went with it
                if 0 <= k < len(w) and k not in self.q.used and w[k] in trade_words + ("still", "currently"):
                    self.q.used.add(k)
            self.last = i
            self.q.open_too = True
            self.add("open", "open trades", lambda t: t.is_open,
                     neg=("closed trades", lambda t: not t.is_open))
        q.has("closed trades", "closed trade", "closed positions")     # what every answer counts anyway
        if q.has("in r", "by r", "r multiple", "r multiples", "in terms of r"):
            self.q.by_r = True
        w = self.w
        for i in range(len(w)):
            m = re.fullmatch(r"(\d(?:\.5)?)(\+)?", w[i]) if i not in self.q.used else None
            if not m:
                continue
            after = w[i + 1] if i + 1 < len(w) else ""
            if after in ("star", "stars") or (i and w[i - 1] == "rated"):
                stars, more = float(m.group(1)), bool(m.group(2)) or " ".join(w[i + 1:i + 4]).find("or more") >= 0 \
                    or " ".join(w[i + 1:i + 4]).find("or above") >= 0 or " ".join(w[i + 1:i + 4]).find("or better") >= 0
                span = [k for k in (i - 1, i, i + 1) if 0 <= k < len(w) and w[k] in ("rated", "star", "stars", w[i])]
                self.q.used.update(span)
                for k in range(i + 1, min(len(w), i + 4)):
                    if w[k] in ("or", "more", "above", "better"):
                        self.q.used.add(k)
                self.add("rating", f"rated {stars:g}{'+' if more else ''} stars",
                         (lambda t, s=stars: t.quality >= s) if more else (lambda t, s=stars: t.quality == s), pos=i)

    def read_measure(self):
        """Every figure asked for, in the order said ("average win vs average loss" asks for two)."""
        table = [
            ("win_rate", ("win rate", "winrate", "win %", "win percentage", "hit rate", "strike rate", "success rate",
                          "how often do i win", "how often i win", "percentage of wins", "% of wins", "accuracy")),
            ("profit_factor", ("profit factor",)),
            ("expectancy", ("expectancy", "expected value", "average per trade", "avg per trade",
                            "per trade on average")),
            ("avg_win", ("average win", "avg win", "average winner", "average winning trade", "average profit",
                         "average winners", "average wins")),
            ("avg_loss", ("average loss", "avg loss", "average loser", "average losing trade", "average losers",
                          "average losses")),
            ("avg_r", ("average r", "avg r", "mean r", "average r multiple")),
            ("avg_rr", ("risk reward", "risk to reward", "risk:reward", "r:r", "rr", "planned rr", "reward to risk")),
            ("avg_risk", ("how much did i risk", "how much i risk", "average risk", "avg risk", "risked",
                          "risk per trade", "risk")),
            ("avg_quality", ("rating", "ratings", "quality", "stars", "grade")),
            ("duration", ("how long", "hold time", "holding time", "held", "hold", "duration", "length", "minutes",
                          "longest", "shortest")),
            ("count", ("how many", "number of", "count", "how often")),
            ("net", ("how much", "how big", "how large", "p/l", "pnl", "p&l", "p and l", "profit", "profits", "net",
                     "made", "make", "earned", "lost", "lose", "money", "dollars", "$", "cost", "costs", "costed",
                     "paid")),
        ]
        found: dict[str, int] = {}
        stop = self.stop_size_said()
        if stop is not None:
            found["avg_risk"] = stop
        for m, phrases in table:
            while (i := self.find(*phrases)) is not None:
                found.setdefault(m, i)
        ms = sorted(found, key=found.get)
        if len(ms) > 1:   # "how much" or "how many" beside a named figure is only the way it was asked
            ms = [m for m in ms if m not in ("net", "count")] or ms[:1]
        self.q.measures = ms
        self.q.measure = ms[0] if ms else ""

    def stop_size_said(self) -> int | None:
        """A stop asked about by its size ("how big is my average stop loss", "my usual stop", "stop size", "how
        wide are my stops"): the risk taken to it. Where it was said, its words marked used; None when no stop was
        asked about that way (a stop that was hit was read before, as how the trade ended)."""
        w, used = self.w, self.q.used
        for i, x in enumerate(w):
            if x not in STOP_NOUNS or i in used:
                continue
            words = {i}
            if i + 1 < len(w) and i + 1 not in used and w[i + 1] in STOP_SIZE_AFTER:
                words.add(i + 1)
            k = i - 1
            most = None
            while k >= 0 and k not in used and i - k <= 4 and (
                    w[k] in STOP_SIZE_LINKS or w[k] in STOP_SIZE_BEFORE or w[k] in STOP_SIZE_MOST or
                    self.number_at(k) is not None):
                if w[k] in STOP_SIZE_BEFORE or w[k] in STOP_SIZE_MOST:
                    words.add(k)
                    if k and w[k - 1] == "how" and k - 1 not in used:
                        words.add(k - 1)
                if w[k] in STOP_SIZE_MOST and most is None:
                    most = k
                k -= 1
            if len(words) > 1:
                used.update(words)
                if most is not None and not any(w[y] in ("average", "avg", "mean", "typical", "usual", "normal")
                                                for y in words):
                    # "my biggest stop loss": the trades listed by the risk taken, most (or least) first
                    self.q.best, self.q.word = STOP_SIZE_MOST[w[most]], w[most]
                    self.q.shape = self.q.shape or "list"
                    self.q.notes.append("Read the size of a stop as the risk taken to it.")
                else:
                    self.q.notes.append("Read the size of your stop as the risk you took to it (the average risk).")
                return min(words)
        return None

    def read_dates(self):
        w, today, used = self.w, self.j.today, self.q.used
        week_start = today - timedelta(days=today.weekday())

        def span(label: str, first: date, last: date, pos: int | None = None, unit: str = "", implied: bool = False):
            a, b = first.isoformat(), last.isoformat()
            self.add("when", label, lambda t: a <= t.trade_date <= b, pos=pos, span=(first, last), unit=unit,
                     implied=implied)

        def period(label: str, first: date, last: date, at: int, unit: str = "", implied: bool = False):
            """A time said at word `at`. "since", "after", "before" or "until" just before it makes it a range:
            "since last week" is from its Monday until today, "before november" is everything up to 31 October."""
            before = w[at - 1] if at and at - 1 not in used else ""
            if before in ("since", "after"):
                used.add(at - 1)
                start = last + timedelta(days=1) if before == "after" else first
                span(f"since {_day(start)}", start, today, pos=at - 1)
            elif before == "before":
                used.add(at - 1)
                span(f"before {_day(first)}", date.min, first - timedelta(days=1), pos=at - 1)
            elif before in ("until", "till"):
                used.add(at - 1)
                span(f"until {_day(last)}", date.min, last, pos=at - 1)
            else:
                span(label, first, last, pos=at, unit=unit, implied=implied)

        self.read_edges(span)
        self.read_nth_of(period)
        if self.has("all time", "ever", "overall", "in total", "since i started", "since i began", "since day one",
                    "from day one", "since the very start", "since the very beginning", "from the very start"):
            pass
        for i in range(len(w) - 2):       # "since the start" of everything, unless it says of what ("… of the month")
            if w[i] in ("since", "from") and w[i + 1] == "the" and EDGES.get(w[i + 2]) == "start" \
                    and not used & {i, i + 1, i + 2} and (i + 3 >= len(w) or w[i + 3] != "of"):
                used.update({i, i + 1, i + 2})
        # "the week before last", "the day before yesterday": one more back than "last week", "yesterday"
        if self.has("day before yesterday"):
            day = today - timedelta(days=2)
            period(_day(day), day, day, self.last, "day")
        if self.has("week before last week", "week before last"):
            first = week_start - timedelta(days=14)
            period(f"week of {_day(first)}", first, first + timedelta(days=6), self.last, "week")
        if self.has("month before last month", "month before last"):
            y, m = divmod(today.year * 12 + today.month - 3, 12)
            first = date(y, m + 1, 1)
            period(f"{first:%B %Y}", first, _month_end(first), self.last, "month")
        if self.has("year before last year", "year before last"):
            y = today.year - 2
            period(str(y), date(y, 1, 1), date(y, 12, 31), self.last, "year")
        # "this morning", "tonight": today, and that part of the day (read with the times of day)
        for i in range(len(w) - 1):
            if w[i] == "this" and i not in used and w[i + 1] in PARTS_OF_DAY and i + 1 not in used:
                used.add(i)
                span("today", today, today, pos=i, unit="day")
        if self.has("tonight"):
            span("today", today, today, unit="day")
            self.add("time", "in the evening", lambda t: _in_minutes(t, *PARTS_OF_DAY["evening"]))
        # "In the last year", "over the last month": with "the" it is the time back from today (the past 12 months),
        # not the calendar one "last year" names; the answer says which. "The last week of november" is not one.
        rolling = {"day": 1, "week": 7, "month": 30, "year": 365}
        for i in range(1, len(w) - 1):
            if w[i - 1] == "the" and w[i] in ("last", "past") and w[i + 1] in rolling and not {i, i + 1} & used \
                    and w[i + 2:i + 3] not in (["of"], ["in"], ["before"]):
                used.update({i - 1, i, i + 1})
                first = today - timedelta(days=rolling[w[i + 1]] - 1)
                span(f"the past {w[i + 1]}", first, today, pos=i - 1, unit="rolling")
                if w[i] == "last" and w[i + 1] != "day":
                    self.q.notes.append(f"Read “the last {w[i + 1]}” as the past {rolling[w[i + 1]]} days, since "
                                        f"{_day(first)}. Say “last {w[i + 1]}” for the calendar {w[i + 1]}.")
        if self.has("today"):
            period("today", today, today, self.last, "day")
        if self.has("yesterday"):
            day = today - timedelta(days=1)
            period("yesterday", day, day, self.last, "day")
        if self.has("this week", "current week", "week to date", "wtd"):
            period("this week", week_start, today, self.last, "week")
        if self.has("last week", "previous week"):
            period("last week", week_start - timedelta(days=7), week_start - timedelta(days=1), self.last, "week")
        if self.has("this month", "current month", "month to date", "mtd"):
            period(f"{today:%B %Y}", today.replace(day=1), today, self.last, "month")
        if self.has("last month", "previous month"):
            last = today.replace(day=1) - timedelta(days=1)
            period(f"{last:%B %Y}", last.replace(day=1), last, self.last, "month")
        if self.has("this year", "current year", "ytd", "year to date"):
            period(str(today.year), date(today.year, 1, 1), today, self.last, "year")
        if self.has("last year", "previous year"):
            period(str(today.year - 1), date(today.year - 1, 1, 1), date(today.year - 1, 12, 31), self.last, "year")
        # "my first trade of the month", "best win of the year": the one so far. Only after a trade ("best day of the
        # week" is a split by weekday).
        current = {"week": ("this week", week_start), "month": (f"{today:%B %Y}", today.replace(day=1)),
                   "year": (str(today.year), date(today.year, 1, 1))}
        for i in range(len(w) - 3):
            if w[i] in TAG_LEAVE - {"long", "longs", "short", "shorts"} and w[i + 1:i + 3] == ["of", "the"] and \
                    w[i + 3] in current and not {i + 1, i + 2, i + 3} & used:
                label, first = current[w[i + 3]]
                used.update({i + 1, i + 2, i + 3})
                span(label, first, today, pos=i + 1, unit=w[i + 3])
        # "last 30 days", "past 2 weeks", "the past month" (a month back from today, not the calendar month)
        units = {"day": 1, "days": 1, "week": 7, "weeks": 7, "month": 30, "months": 30, "year": 365, "years": 365}
        for i in range(len(w) - 1):
            if w[i] in ("last", "past", "previous") and i not in used and i + 1 not in used:
                n, at = self.count_at(i + 1)        # "last 2 weeks", "past couple of weeks", "last few days"
                unit = w[at] if at < len(w) and at not in used else ""
                n = n or 1
                if unit in MARKET_DAY_WORDS and w[at + 1:at + 2] in (["day"], ["days"]) and at + 1 not in used:
                    # "the last 5 trading days": Monday to Friday, back from today
                    days_back, d = [], today
                    while len(days_back) < n:
                        if d.weekday() < 5:
                            days_back.append(d)
                        d -= timedelta(days=1)
                    used.update(range(i, at + 2))
                    span(f"the last {n} {unit} days ({_day(days_back[-1])} to {_day(today)})" if n != 1 else
                         f"the last {unit} day ({_day(days_back[0])})", days_back[-1], today, pos=i, unit="rolling")
                    continue
                if unit in ("day", "days") and (w[at + 1:at + 3] in (["i", "traded"], ["of", "trading"]) or
                                                w[at + 1:at + 2] in (["traded"],)):
                    # "my last 3 days I traded": the last 3 days with trades in the journal
                    traded = sorted({date.fromisoformat(t.trade_date) for t in self.j.trades
                                     if date.fromisoformat(t.trade_date) <= today}, reverse=True)[:n]
                    if traded:
                        said = 2 if w[at + 1] in ("i", "of") else 1
                        used.update(range(i, at + 1 + said))
                        span(f"the last {n} day{'s' * (n != 1)} with trades ({_day(traded[-1])} to {_day(traded[0])})",
                             traded[-1], traded[0], pos=i, unit="rolling")
                        continue
                days = units.get(unit)
                if days and (n > 1 or unit.endswith("s") or w[i] == "past"):
                    used.update(range(i, at + 1))
                    name = unit.rstrip("s")
                    span(f"the last {n} {name}s" if n != 1 else f"the past {name}",
                         today - timedelta(days=n * days - 1), today, pos=i, unit="rolling")
        # "2 weeks ago", "a month ago": that day, calendar week, month or year
        for i, word in enumerate(w):
            if word != "ago" or i in used or i < 2 or {i - 1, i - 2} & used:
                continue
            unit = w[i - 1].rstrip("s")
            n = self.number_at(i - 2) or (1 if w[i - 2] in ("a", "an", "one") else None)
            if n is None or unit not in ("day", "week", "month", "year"):
                continue
            if unit == "day":
                first = last = today - timedelta(days=n)
                label = _day(first)
            elif unit == "week":
                first = week_start - timedelta(days=7 * n)
                last, label = first + timedelta(days=6), f"week of {_day(first)}"
            elif unit == "month":
                y, m = divmod(today.year * 12 + today.month - 1 - n, 12)
                first = date(y, m + 1, 1)
                last, label = _month_end(first), f"{first:%B %Y}"
            else:
                first, last, label = date(today.year - n, 1, 1), date(today.year - n, 12, 31), str(today.year - n)
            used.update({i - 2, i - 1, i})
            span(f"{n} {unit}{'s' * (n != 1)} ago ({label})", first, last, pos=i - 2, unit=unit)
        # Dates: "3 dec", "dec 3", "3rd of december", "2026-12-03", "13/11"; with "since", "before", "after",
        # "from … to", "between … and"
        found: list[tuple[int, int, date | None, bool]] = []        # (first word, last word, date, year not said)
        for i, word in enumerate(w):
            if i in used:
                continue
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", word):
                try:
                    found.append((i, i, date.fromisoformat(word), False))
                except ValueError:
                    pass
                continue
            num = re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{4}|\d{2}))?", word)
            if num:
                a, b = int(num.group(1)), int(num.group(2))
                year = (int(num.group(3)) + (2000 if len(num.group(3)) == 2 else 0)) if num.group(3) else None
                # Like a typed date anywhere in the journal: a number over 12 is the day. When both could be the
                # month, it isn't guessed at: the answer says so.
                if a > 12 >= b or a == b:
                    found.append(self._dated(i, i, a, b, year))
                elif b > 12 >= a:
                    found.append(self._dated(i, i, b, a, year))
                elif a <= 12 and b <= 12:
                    used.add(i)
                    self.q.unclear.append(
                        f"I can't tell which day “{word}” is: {a} {_mon(b)} or {b} {_mon(a)}. Write the month as a "
                        f"word, like “{b} {_mon(a).lower()}” or “{a} {_mon(b).lower()}”, and ask again.")
                continue
            # A day said as a number ("3", "3rd") or a word ("third", "twenty-first"): a word only with "of" after it
            # or a word before it that places a day ("on the first", "since the third"), as "the first trade" isn't one
            day = re.fullmatch(r"(\d{1,2})(st|nd|rd|th)?", word)
            in_words = word in DAY_ORDINALS
            nth = int(day.group(1)) if day else DAY_ORDINALS.get(word)
            ordinal = in_words or bool(day and day.group(2))
            after = w[i + 1] if i + 1 < len(w) else ""
            the = i and w[i - 1] == "the" and i - 1 not in used
            k = i + 2 if after == "of" else i + 1
            if nth and k < len(w) and w[k] in MONTHS and (not in_words or k == i + 2):
                # "from the 1st of november to …": "the" goes with it, so the word before it says how it is used
                found.append(self._dated(i - 1 if the and ordinal else i, k, nth, MONTHS[w[k]]))
            elif nth and ordinal and the and after not in NOT_A_DAY and after not in WEEKDAY_WORDS and \
                    after not in NUMBER_WORDS and not after.isdigit() and (not in_words or (
                        i >= 2 and w[i - 2] in DAY_PREPS and i - 2 not in used)):
                # "on the 3rd", "since the 1st": that day of this month, or of last month when it hasn't come yet
                d = _day_of_month(today, nth)
                if d:
                    found.append((i - 1, i, d, False))
            elif word in MONTHS and i + 1 < len(w) and (
                    (re.fullmatch(r"(\d{1,2})(st|nd|rd|th)?", after) and not re.fullmatch(r"\d{4}", after)) or (
                    after in DAY_ORDINALS and (i + 2 >= len(w) or w[i + 2] not in NOT_A_DAY))):
                n = int(re.match(r"\d+", after).group()) if after[:1].isdigit() else DAY_ORDINALS[after]
                found.append(self._dated(i, i + 1, n, MONTHS[word]))
        found = [f for f in found if f[2] is not None]
        claimed: set[int] = set()
        joins = ("to", "until", "till", "-", "and", "through")
        for n, (a, b, d, implied) in enumerate(found):
            claimed.update(range(a, b + 1))
            before = w[a - 1] if a else ""
            if before in ("since", "from", "after", "between") and n + 1 < len(found) and \
                    w[found[n + 1][0] - 1] in joins:
                continue   # the start of a range: handled with its end
            prev = found[n - 1] if n and w[a - 1] in joins else None
            if prev and (w[prev[0] - 1] if prev[0] else "") in ("since", "from", "after", "between"):
                span(f"{_day(prev[2])} to {_day(d)}", prev[2], d, pos=prev[0] - 1)
                claimed.update({prev[0] - 1, a - 1})
            elif before in ("since", "from", "after"):
                first = d + timedelta(days=1) if before == "after" else d
                span(f"since {_day(first)}", first, today, pos=a - 1)
                claimed.add(a - 1)
            elif before in ("before", "until", "till"):
                span(f"before {_day(d)}", date.min, d - timedelta(days=1 if before == "before" else 0), pos=a - 1)
                claimed.add(a - 1)
            else:
                span(_day(d), d, d, pos=a, unit="day", implied=implied)
        used.update(claimed)
        # Months on their own: "in november", "november 2026", "since october", "last december", "before november",
        # "from october to december"
        for i, word in enumerate(w):
            if i in used or word not in MONTHS or (word == "may" and not self._month_context(i)):
                continue
            first, last, at, implied = self._month(i)
            k = i + 1 + (i + 1 in used and re.fullmatch(r"20\d\d", w[i + 1] if i + 1 < len(w) else "") is not None)
            if at and w[at - 1] in ("from", "between") and at - 1 not in used and k + 1 < len(w) and \
                    w[k] in ("to", "until", "till", "through", "-", "and") and w[k + 1] in MONTHS and k + 1 not in used:
                _f, end, _a, _i = self._month(k + 1)
                if end < first:
                    end = end.replace(year=end.year + 1)
                used.update({at - 1, k})
                span(f"{first:%B %Y} to {end:%B %Y}", first, end, pos=at - 1)
                continue
            period(f"{first:%B %Y}", first, last, at, "month", implied)
        # A year on its own: "in 2026"
        for i, word in enumerate(w):
            if i not in used and re.fullmatch(r"20\d\d", word):
                used.add(i)
                period(word, date(int(word), 1, 1), date(int(word), 12, 31), i, "year")
        # Weekdays: "on fridays" (every Friday; two of them make a comparison), "last friday", "since monday"
        for i, word in enumerate(w):
            if i in used or word not in WEEKDAY_WORDS:
                continue
            used.add(i)
            n = WEEKDAY_WORDS[word]
            name = WEEKDAYS[n].capitalize()
            prev = w[i - 1] if i and i - 1 not in used else ""
            one = not word.endswith("s") or word in ("tues", "thurs")
            latest = today - timedelta(days=(today.weekday() - n - 1) % 7 + 1)      # the latest one before today
            if one and w[i + 1:i + 3] == ["before", "last"] and not used & {i + 1, i + 2}:
                used.update({i + 1, i + 2})        # "the friday before last": the one before that
                d = latest - timedelta(days=7)
                period(f"{name} {_day(d)}", d, d, i, "day")
            elif one and prev in ("last", "previous"):     # "since last friday" runs from it until today
                used.add(i - 1)
                period(f"{name} {_day(latest)}", latest, latest, i - 1, "day")
            elif one and prev == "this":
                used.add(i - 1)
                d = week_start + timedelta(days=n)
                span(f"{name} {_day(d)}", d, d, pos=i - 1, unit="day")
            elif one and prev in ("since", "after", "before", "until", "till"):    # the latest one, today counting
                d = today - timedelta(days=(today.weekday() - n) % 7)
                period(f"{name} {_day(d)}", d, d, i, "day")
            elif not one and (back := next(((s, c) for s in (i - 2, i - 3, i - 4) if s >= 0 and s not in used
                                            and w[s] in ("last", "past", "previous")
                                            and (c := self.count_at(s + 1))[1] == i and c[0]), None)):
                # "the last 2 fridays": those Fridays, the latest one before today and the ones before it
                s, count = back[0], back[1][0]
                used.update(range(s, i))
                first = latest - timedelta(days=7 * (count - 1))
                span(f"{_day(first)} to {_day(latest)}", first, latest, pos=s, unit="rolling")
                self.add("weekday", name + "s", lambda t, n=n: date.fromisoformat(t.trade_date).weekday() == n, pos=i)
            else:
                self.add("weekday", name + "s", lambda t, n=n: date.fromisoformat(t.trade_date).weekday() == n, pos=i)
        if self.has("weekends", "weekend"):
            self.add("weekday", "weekends", lambda t: date.fromisoformat(t.trade_date).weekday() >= 5)
        if self.has("weekdays"):
            self.add("weekday", "weekdays", lambda t: date.fromisoformat(t.trade_date).weekday() < 5)

    def read_edges(self, span: Callable[..., None]):
        """"Since the start of the month", "from the beginning of november", "before the end of last week", "until
        the end of 2026": the first or last day of a time, made a range by the word before it. Said without one ("at
        the start of the month") it doesn't say which days, so its words are left to be named."""
        w, used, today = self.w, self.q.used, self.j.today
        for i, x in enumerate(w):
            if x not in EDGES or i in used or w[i + 1:i + 2] != ["of"]:
                continue
            b = i - 1 - (i > 0 and w[i - 1] == "the")
            before = w[b] if b >= 0 and b not in used else ""
            if before not in ("since", "from", "after", "before", "until", "till"):
                continue
            k = i + 2 + (w[i + 2:i + 3] == ["the"])
            ref = self._time_named(k)
            if ref is None:
                continue
            first, last, end = ref
            point = first if EDGES[x] == "start" else last
            if before in ("since", "from", "after"):
                start = point + timedelta(days=1) if before == "after" else point
                span(f"since {_day(start)}", start, today, pos=b)
            else:
                stop = point - timedelta(days=1) if before == "before" else point
                span(f"before {_day(point)}" if before == "before" else f"until {_day(stop)}", date.min, stop, pos=b)
            used.update(range(b, end + 1))

    def read_nth_of(self, period: Callable[..., None]):
        """A part of a named time, counted from its start or end: "the last friday of november", "the first monday of
        the month", "the 2nd tuesday in december", "the last day of november", "the first week of december", "the 3rd
        of last month". Read before the times themselves, so "november" or "last month" isn't taken as a time of its
        own and then set against the part. "The first friday" with no time after it is this month's; "last friday"
        alone is the latest Friday (read with the weekdays)."""
        w, used, today = self.w, self.q.used, self.j.today
        for i, x in enumerate(w):
            if i in used or i + 1 >= len(w) or i + 1 in used:
                continue
            the = i > 0 and w[i - 1] == "the" and i - 1 not in used
            start = i - the
            day = re.fullmatch(r"(\d{1,2})(st|nd|rd|th)", x)
            number = int(day.group(1)) if day else DAY_ORDINALS.get(x)
            if number and w[i + 1] == "of" and not (i + 2 < len(w) and w[i + 2] in MONTHS):
                # "the 3rd of december" is read with the dates, where "from … to …" can join it
                month = self._month_named(i + 2)                         # "the 3rd of the month", "… of last month"
                if month is None:
                    continue
                first, end = month
                used.update(range(start, end + 1))
                try:
                    d = first.replace(day=number)
                except ValueError:
                    self.q.unclear.append(f"{first:%B %Y} has no day {number}.")
                    continue
                period(_day(d), d, d, start, "day")
                continue
            if x not in WEEKDAY_ORDINALS:
                continue
            part = w[i + 1]
            if part in ("day", "week"):
                n = None
            elif part in WEEKDAY_WORDS and (not part.endswith("s") or part in ("tues", "thurs")):
                n = WEEKDAY_WORDS[part]
            else:
                continue
            nth = WEEKDAY_ORDINALS[x]
            ref = None
            if i + 2 < len(w) and w[i + 2] in ("of", "in") and i + 2 not in used:
                before = set(used)
                ref = self._time_named(i + 3 + (w[i + 3:i + 4] == ["the"]))
                if ref is not None and (ref[1] - ref[0]).days < (6 if part == "day" else 27):
                    used.clear()            # "the first friday of the week" names no one Friday
                    used.update(before)
                    ref = None
            if ref is None:
                if nth == -1 or n is None or not the:
                    continue            # "last friday" is the latest one; "first friday trade" not a day
                first = today.replace(day=1)
                ref = (first, _month_end(first), i + 1)
            first, last, end = ref
            where = f"{first:%B %Y}" if first.day == 1 and last == _month_end(first) and first.month == last.month \
                else str(first.year) if (first.month, first.day, last.month, last.day) == (1, 1, 12, 31) \
                else f"{_day(first)} to {_day(last)}"
            used.update(range(start, end + 1))
            if part == "week":          # the first 7 days of it, the next 7, …, or the last 7
                weeks = (last - first).days // 7 + 1
                if abs(nth) > weeks:
                    self.q.unclear.append(f"There is no {x} week in {where}.")
                    continue
                a = first + timedelta(days=7 * (nth - 1)) if nth > 0 else last - timedelta(days=6)
                b = min(a + timedelta(days=6), last)
                period(f"{_day(a)} to {_day(b)}", a, b, start, "week")
                continue
            days = [first + timedelta(days=d) for d in range((last - first).days + 1)
                    if n is None or (first + timedelta(days=d)).weekday() == n]
            name = WEEKDAYS[n].capitalize() if n is not None else "day"
            said = f"the {x} {name} of {where}"
            if abs(nth) > len(days):
                self.q.unclear.append(f"There is no {x} {name} in {where}.")
                continue
            d = days[nth - 1] if nth > 0 else days[-1]
            if d > today:
                so_far = [dd for dd in days if dd <= today]
                if nth == -1 and so_far and n is not None:
                    self.q.notes.append(f"Read “{said}” as the latest one so far, {_day(so_far[-1])}: "
                                        f"the last one, {_day(d)}, is still to come.")
                    d = so_far[-1]
                else:
                    self.q.notes.append(f"{said[:1].upper() + said[1:]} is {_day(d)}, still to come.")
            period(f"{name} {_day(d)}" if n is not None else _day(d), d, d, start, "day")

    def _month_named(self, k: int) -> tuple[date, int] | None:
        """A single month named from word `k` on ("the month", "last month", "november"): (its first day, its last
        word), its words marked used. None, and nothing marked, when no one month is named there."""
        before = set(self.q.used)
        ref = self._time_named(k + (self.w[k:k + 1] == ["the"]))
        if ref is not None and ref[0].day == 1 and ref[1] == _month_end(ref[0]):
            return ref[0], ref[2]
        self.q.used.clear()
        self.q.used.update(before)
        return None

    def _time_named(self, k: int) -> tuple[date, date, int] | None:
        """The time named from word `k` on ("the month", "this week", "last month", "november", "last november",
        "2026"): (first day, last day, its last word), its words marked used; None when no time is named there."""
        w, used, today = self.w, self.q.used, self.j.today
        at = lambda n: w[n] if 0 <= n < len(w) and n not in used else ""  # noqa: E731
        week_start = today - timedelta(days=today.weekday())
        current = {"week": (week_start, week_start + timedelta(days=6)),
                   "month": (today.replace(day=1), _month_end(today.replace(day=1))),
                   "year": (date(today.year, 1, 1), date(today.year, 12, 31))}
        back = at(k) in ("last", "previous")
        unit_at = k + 1 if at(k) in ("this", "current", "last", "previous") else k
        if at(unit_at) in current:
            first, last = current[at(unit_at)]
            if back:
                if at(unit_at) == "week":
                    first, last = first - timedelta(days=7), last - timedelta(days=7)
                elif at(unit_at) == "month":
                    last = first - timedelta(days=1)
                    first = last.replace(day=1)
                else:
                    first, last = date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
            used.update(range(k, unit_at + 1))
            return first, last, unit_at
        month_at = k + 1 if at(k) in ("this", "last", "previous") else k
        if at(month_at) in MONTHS:
            first, last, _at, _implied = self._month(month_at)
            used.update(range(k, month_at + 1))
            return first, last, month_at + (month_at + 1 < len(w) and re.fullmatch(r"20\d\d", w[month_at + 1]) is
                                            not None)
        if re.fullmatch(r"20\d\d", at(k)):
            used.add(k)
            return date(int(w[k]), 1, 1), date(int(w[k]), 12, 31), k
        return None

    def _month(self, i: int) -> tuple[date, date, int, bool]:
        """The month named at word `i`, its words marked used: (first day, last day, where it was said, year not said).
        "last december" is the latest December that is over; a month with no year is the latest one so far."""
        w, today, used = self.w, self.j.today, self.q.used
        month, year, at = MONTHS[w[i]], None, i
        used.add(i)
        if i + 1 < len(w) and i + 1 not in used and re.fullmatch(r"20\d\d", w[i + 1]):
            year = int(w[i + 1])
            used.add(i + 1)
        implied = year is None
        prev = w[i - 1] if i and i - 1 not in used else ""
        if year is None and prev in ("last", "previous"):
            year, at, implied = (today.year if month < today.month else today.year - 1), i - 1, False
            used.add(i - 1)
        elif year is None and prev == "this":
            year, at, implied = today.year, i - 1, False
            used.add(i - 1)
        year = year or (today.year if month <= today.month else today.year - 1)
        first = date(year, month, 1)
        return first, _month_end(first), at, implied

    def _month_context(self, i: int) -> bool:
        """'may' is a month only where a month fits ("in may", "may 2026", "may 3", "last may")."""
        w = self.w
        return (i and w[i - 1] in ("in", "since", "of", "during", "from", "for", "last", "this", "before", "until",
                                   "after", "previous")) or (
            i + 1 < len(w) and re.fullmatch(r"\d{1,4}(st|nd|rd|th)?", w[i + 1]) is not None)

    def _dated(self, a: int, b: int, day: int, month: int, year: int | None = None
               ) -> tuple[int, int, date | None, bool]:
        """(first word, last word, the date, whether its year was left out). A year may follow ("3 dec 2026")."""
        if year is None and b + 1 < len(self.w) and re.fullmatch(r"20\d\d", self.w[b + 1]):
            year, b = int(self.w[b + 1]), b + 1
        today = self.j.today
        try:
            d = date(year or today.year, month, day)
        except ValueError:
            return a, b, None, False
        if year is None and d > today:
            d = d.replace(year=d.year - 1)
        return a, b, d, year is None

    def read_times_of_day(self):
        w, used = self.w, self.q.used
        # "after lunch", "before lunch": from the end of lunch on, or up to its start
        if self.has("after lunch", "after lunchtime"):
            self.add("time", f"after {_hhmm(PARTS_OF_DAY['lunch'][1])}",
                     lambda t: _in_minutes(t, PARTS_OF_DAY["lunch"][1], 24 * 60))
        if self.has("before lunch", "before lunchtime"):
            self.add("time", f"before {_hhmm(PARTS_OF_DAY['lunch'][0])}",
                     lambda t: _in_minutes(t, 0, PARTS_OF_DAY["lunch"][0]))
        for name, (start, end) in PARTS_OF_DAY.items():
            if self.has(name, name + "s", "in the " + name, "at " + name):
                self.add("time", f"in the {name}" if name != "lunch" else "around lunch",
                         lambda t, s=start, e=end: _in_minutes(t, s, e))
        times: list[tuple[int, int]] = []
        not_hours = COUNT_NOUNS | {"trade", "loss", "win", "day", "days", "week", "weeks", "month", "months", "year",
                                   "years", "hour", "hours", "minute", "minutes", "min", "mins", "star", "stars", "r",
                                   "of", "in", "percent", "%"}
        for i, word in enumerate(w):
            if i in used:
                continue
            minutes = _clock(word)
            before = w[i - 1] if i else ""
            after = w[i + 1] if i + 1 < len(w) else ""
            if minutes is None and re.fullmatch(r"\d{1,2}", word) and int(word) <= 23 and after not in not_hours \
                    and after not in MONTHS and (
                    before in ("after", "before", "at", "from", "since", "until", "till", "between") or (
                    before in ("and", "to", "-") and times and times[-1][0] == i - 2)):
                # A bare hour: "after 10". 13 to 23 are a 24-hour clock; 7 to 11 are taken as morning and 1 to 6
                # as afternoon (the trading day), and the answer says how it was read.
                h = int(word)
                minutes = h * 60 if h == 0 or h >= 12 else (h * 60 if h >= 7 else (h + 12) * 60)
                if 1 <= h <= 12:
                    self.q.notes.append(f"Read “{word}” as {_hhmm(minutes)}: add am or pm to be sure.")
            if minutes is not None:
                times.append((i, minutes))
        for n, (i, minutes) in enumerate(times):
            before = w[i - 1] if i else ""
            if before in ("between", "from") and n + 1 < len(times) and w[times[n + 1][0] - 1] in ("and", "to", "-"):
                end = times[n + 1][1]
                used.update({i - 1, i, times[n + 1][0] - 1, times[n + 1][0]})
                self.add("time", f"between {_hhmm(minutes)} and {_hhmm(end)}",
                         lambda t, s=minutes, e=end: _in_minutes(t, s, e), pos=i - 1)
            elif before in ("after", "from", "since") and i not in used:
                used.update({i - 1, i})
                self.add("time", f"after {_hhmm(minutes)}", lambda t, s=minutes: _in_minutes(t, s, 24 * 60),
                         pos=i - 1)
            elif before in ("before", "until", "till") and i not in used:
                used.update({i - 1, i})
                self.add("time", f"before {_hhmm(minutes)}", lambda t, e=minutes: _in_minutes(t, 0, e), pos=i - 1)
            elif before == "at" and i not in used:
                used.update({i - 1, i})
                hour = minutes // 60
                self.add("time", f"in the {fmt_hour(hour)} hour",
                         lambda t, h=hour: t.hour == h, pos=i - 1)

    def read_names(self):
        """Symbols, accounts, strategies, sessions and tags: whatever this journal has, matched as whole words."""
        j = self.j
        symbols = sorted({t.symbol for t in j.trades if t.symbol}, key=len, reverse=True)
        for s in symbols:
            low = s.lower()
            if self.has(low, low.rstrip("!1"), low + "s"):
                self.add("symbol", s, lambda t, s=s: t.symbol == s)
        for name, roots in SYMBOL_NAMES.items():
            mine = [s for s in symbols if any(_root(s) == r for r in roots)]
            if mine and self.has(name):
                self.add("symbol", f"{name} ({', '.join(sorted(mine))})", lambda t, m=tuple(mine): t.symbol in m)
        for a in sorted(j.accounts, key=lambda a: len(a.name), reverse=True):
            name = _said(a.name)
            if name and (self.has(name + " account", "account " + name, name)):
                self.add("account", f"account {a.name}", lambda t, i=a.id: t.account_id == i)
        for s in sorted(j.strategies, key=len, reverse=True):
            name = _said(s)
            if name and self.has(name + " strategy", name + " setup", name):
                self.add("strategy", f"strategy {s}", lambda t, s=s: t.strategy == s)
        if self.has("no strategy", "without a strategy", "without strategy"):
            self.add("strategy", NO_STRATEGY.lower(), lambda t: not t.strategy)
        for s in SESSIONS:
            name = s.lower()
            words = [name + " session", name + " open", name] + (["ny session", "ny open", "ny", "us session",
                                                                  "us open"] if s == "New York" else [])
            if s == "Asian":
                words += ["asia session", "asia open", "asia", "tokyo session", "tokyo open", "tokyo"]
            if self.has(*words):
                self.add("session", f"{s} session", lambda t, s=s: s in t.sessions)
        # Tags of one word ("News"); a tag of several words was read first, whole (read_whole_phrases)
        for tag in sorted(j.tags.values(), key=lambda t: len(t.name), reverse=True):
            name = _said(tag.name)
            if name and " " not in name and self.has(*_tag_names(name)):
                self.add("tag", tag.name, lambda t, i=tag.id: i in t.tag_ids)

    def read_tag_first_words(self):
        """A tag's first word on its own ("FOMO" for "FOMO entry", "revenge" for "Revenge trade"), read last so it only
        takes a word nothing else wanted, and never a word with its own meaning ("closed", "held", "early" …)."""
        tags = self.j.tags.values()
        firsts = [_said(t.name).split()[0] for t in tags if _said(t.name)]
        for tag in sorted(tags, key=lambda t: len(t.name), reverse=True):
            name = _said(tag.name)
            first = name.split()[0] if name else ""
            if " " in name and len(first) >= 4 and first not in FILLER | RELATIVE | NEGATORS | OWN_MEANING \
                    and firsts.count(first) == 1 and self.has(first, first + "s"):
                self.add("tag", tag.name, lambda t, i=tag.id: i in t.tag_ids)

    def read_traits(self):
        h = self.has
        if h("long trades", "longs", "long", "buys", "buy trades", "bought", "buying"):
            self.add("side", "long", lambda t: _side(t) == "long")
        if h("short trades", "shorts", "short", "sells", "sell trades", "sold", "selling", "shorting"):
            self.add("side", "short", lambda t: _side(t) == "short")
        # "losing days", "green weeks": a day is losing when its net is below zero, whatever its trades were
        for unit in ("day", "week", "month"):
            for result, words in (("loss", ("losing", "red", "negative")), ("win", ("winning", "green", "positive",
                                                                                   "profitable"))):
                if h(*[f"{x} {unit}s" for x in words] + [f"{x} {unit}" for x in words]):
                    # "winning days vs losing days": both, side by side
                    self.q.group_outcome = result if self.q.group_outcome in ("", result) else "both"
                    self.q.split = self.q.split or unit
        w, used = self.w, self.q.used
        day_words = {"loss": ("losing", "red", "negative"), "win": ("winning", "green", "positive", "profitable")}
        joins = COMPARE_WORDS | {"and", "to", "with"}
        if self.q.group_outcome in ("loss", "win"):     # "winning vs losing days": the first side said bare
            other = day_words["win" if self.q.group_outcome == "loss" else "loss"]
            for i, x in enumerate(w):
                if i not in used and x in other and any(0 <= k < len(w) and w[k] in joins for k in (i - 1, i + 1)):
                    used.add(i)
                    self.q.group_outcome = "both"
                    break
        if h("losing trades", "losing trade", "losers", "losses", "loss trades", "lost trades", "red trades",
             "loss", "loser"):
            self.add("outcome", "losses", lambda t: t.is_loss)
        if h("winning trades", "winning trade", "winners", "wins", "won trades", "green trades", "winner"):
            self.add("outcome", "wins", lambda t: t.is_win)
        if h("break even", "breakeven", "break-even", "scratch", "scratches", "be trades"):
            self.add("outcome", "break-even", lambda t: t.is_breakeven)
        # "my last win", "my biggest win": one winning trade ("win" alone is not taken, as in "do I win more on …")
        for i, x in enumerate(w):
            if x == "win" and i not in used and i and w[i - 1] in ("last", "latest", "first", "recent", "previous",
                                                                     "newest", "oldest", "earliest", "biggest",
                                                                     "largest", "best"):
                self.last = i
                used.add(i)
                self.add("outcome", "wins", lambda t: t.is_win)
                break
        # "winning vs losing", "average hold on winning vs losing": both sides said bare
        if not self.q.group_outcome and not any(f.kind == "outcome" for f in self.q.filters):
            bare = {"winning": "win", "won": "win", "losing": "loss", "lost": "loss"}
            for i, x in enumerate(w):
                ends = [k for k in (i + 2, i + 3) if k < len(w) and x in bare and w[k] in bare and bare[w[k]] != bare[x]
                        and all(y in joins for y in w[i + 1:k]) and not used & set(range(i, k + 1))]
                if ends:
                    for at in (i, ends[0]):
                        self.last = at
                        used.add(at)
                        if bare[w[at]] == "loss":
                            self.add("outcome", "losses", lambda t: t.is_loss)
                        else:
                            self.add("outcome", "wins", lambda t: t.is_win)
                    used.update(range(i + 1, ends[0]))
                    break
        # "winning vs losing trades": a bare "winning" or "losing" beside the other side of a comparison
        if any(f.kind == "outcome" for f in self.q.filters):
            for i, x in enumerate(w):
                if i not in self.q.used and x in ("winning", "losing", "won", "lost") and any(
                        0 <= k < len(w) and w[k] in COMPARE_WORDS | {"and"} for k in (i - 1, i + 1)):
                    self.last = i
                    self.q.used.add(i)
                    if x in ("losing", "lost"):
                        self.add("outcome", "losses", lambda t: t.is_loss)
                    else:
                        self.add("outcome", "wins", lambda t: t.is_win)
        if h("broke my rules", "broke the rules", "broken rules", "broke rules", "rules broken", "breaking my rules",
             "breaking rules", "didn't follow my rules", "didnt follow my rules", "not following my rules",
             "didn't follow the rules", "against my rules", "rule breaks", "rule break", "off plan", "off-plan",
             "break my rules", "break the rules", "break rules", "broken my rules", "broken the rules"):
            self.add("rules", "rules broken", lambda t: t.rules_followed is False,
                     neg=("rules followed", lambda t: t.rules_followed is True))
        if h("followed my rules", "followed the rules", "following my rules", "rules followed", "followed rules",
             "followed my plan", "on plan", "by the rules", "by my rules", "rule following", "follow my rules",
             "follow the rules", "follow my plan", "follow rules", "follow the plan", "stuck to my rules",
             "stick to my rules", "stick to the rules", "stuck to the rules"):
            self.add("rules", "rules followed", lambda t: t.rules_followed is True,
                     neg=("rules broken", lambda t: t.rules_followed is False))
        rules = [f for f in self.q.filters if f.kind == "rules"]
        if len(rules) == 1 and h("when i don't", "when i dont", "when i didn't", "when i didnt", "when i do not",
                                 "when i did not", "or not", "vs not", "versus not", "when not", "or don't",
                                 "or didn't"):
            if rules[0].label == "rules followed":
                self.add("rules", "rules broken", lambda t: t.rules_followed is False)
            else:
                self.add("rules", "rules followed", lambda t: t.rules_followed is True)
        asks_which = any(self.w[i - 1] in ("which", "what", "by", "per", "each", "my", "biggest", "worst", "costliest",
                                          "common", "frequent")
                         for i, x in enumerate(self.w) if x in ("mistake", "mistakes") and i)
        tags = self.j.tags

        def mistaken(t: Trade) -> bool:
            return any(i in tags and is_mistake(tags[i]) for i in t.tag_ids)
        if h("clean trades", "no mistakes", "without mistakes", "without a mistake", "no mistake", "mistake free",
             "mistake-free"):
            self.add("mistake", "no mistake tags", lambda t: not mistaken(t),
                     neg=("with a mistake tag", mistaken))
        if not asks_which and h("mistakes", "mistake", "errors"):    # "not" before it: see add()
            self.add("mistake", "with a mistake tag", mistaken, neg=("no mistake tags", lambda t: not mistaken(t)))
        if h("partials", "partial", "scaled out", "scaling out", "took partials", "closed in parts"):
            self.add("partials", "closed in parts", lambda t: bool(t.exits))
        if h("without a screenshot", "without screenshots", "no screenshot", "no screenshots", "missing screenshot",
             "missing screenshots"):
            self.add("screenshot", "no screenshot", lambda t: not t.images and not t.screenshot)
        elif h("with a screenshot", "with screenshots", "screenshots", "screenshot"):
            self.add("screenshot", "with a screenshot", lambda t: bool(t.images or t.screenshot))
        if h("flagged for review", "needs review", "need review", "marked for review", "flagged", "to review"):
            self.add("review", "flagged for review", lambda t: t.needs_review)
        if h("a+", "a+ setups", "5 star", "five star", "best rated", "top rated"):
            self.add("rating", "rated 5", lambda t: t.quality >= 5)

    def read_split(self):
        """'by symbol', 'which weekday', 'best day', 'each month'…"""
        splits = [
            ("weekday", ("day of the week", "day of week", "weekday", "weekdays", "days of the week")),
            ("hour", ("time of day", "hour", "hours", "time", "times of day", "what time")),
            ("day", ("day", "days", "date", "dates", "session day")),
            ("week", ("week", "weeks")),
            ("month", ("month", "months")),
            ("year", ("year", "years")),
            ("symbol", ("symbol", "symbols", "instrument", "instruments", "market", "markets", "ticker", "tickers",
                        "contract", "contracts", "product", "products", "asset", "assets", "futures")),
            ("strategy", ("strategy", "strategies", "setup", "setups", "playbook")),
            ("session", ("session", "sessions")),
            ("account", ("account", "accounts")),
            ("side", ("side", "direction", "long or short", "longs or shorts", "long vs short", "longs vs shorts")),
            ("mistake", ("mistake", "mistakes", "tag", "tags")),
            ("exit", ("exit", "exits", "how it ended", "how they ended", "outcome", "outcomes", "exit type")),
            ("rating", ("rating", "ratings", "quality", "stars")),
        ]
        markers = ("by", "per", "each", "every", "which", "what", "best", "worst", "most", "least", "highest", "lowest",
                   "top", "bottom", "biggest", "smallest", "for each", "across", "split by", "broken down by",
                   "breakdown by", "profitable", "strongest", "weakest", "favourite", "favorite")
        w = self.w
        for kind, phrases in splits:
            for phrase in phrases:
                parts = phrase.split()
                for i in range(len(w) - len(parts) + 1):
                    if w[i:i + len(parts)] != parts or any(i + k in self.q.used for k in range(len(parts))):
                        continue
                    before = " ".join(w[max(0, i - 3):i])
                    if not any(re.search(rf"\b{re.escape(m)}\b", before) for m in markers):
                        continue
                    if kind == "day" and self.q.split:
                        continue
                    self.q.used.update(range(i, i + len(parts)))
                    self.q.split = self.q.split or kind
                    break
        if self.q.split and not self.q.shape:
            self.q.shape = "split"
        # "most recent" is the newest, never the best: read whole, before "most" alone can be taken
        recent = self.find("most recent", "most recently", "least recent", "least recently")
        # "most losses", "fewest trades", "which weekday do I trade the most", "most common mistake": a count,
        # whatever else was said
        counted_by = ""         # the verb a count was asked with ("what do I trade the most")
        for i, x in enumerate(w):
            if i in self.q.used or x not in ("most", "fewest", "least") or self.q.best is not None:
                continue
            nxt = [y for y in w[i + 1:i + 3]]
            noun = nxt[:1] and (nxt[0] in COUNT_NOUNS or (nxt[0] in ("losing", "winning") and nxt[1:2] == ["trades"]))
            often = nxt[:1] and nxt[0] in ("common", "frequent", "often", "frequently")
            # "trade the most", "which strategy do I use the most": how often, not how much
            v = i - 1 - (i > 1 and w[i - 1] == "the")
            verb = v >= 0 and v not in self.q.used and w[v] in COUNT_VERBS
            if noun or often or (verb and self.q.measure in ("", "count") and
                                 not (nxt[:1] and nxt[0] in ("money", "profit"))):
                self.q.used.add(i)
                if often:
                    self.q.used.add(i + 1)
                if verb:
                    self.q.used.update(range(v, i))
                    counted_by = w[v]
                self.q.measure, self.q.measures = "count", ["count"]
                self.q.best, self.q.word = x == "most", x
        said = self.q.best is not None       # "lose the most", read before the figures took "lose"
        best = None if said else self.find("best", "most profitable", "highest", "strongest", "top", "most",
                                           "favourite", "favorite", "biggest winning", "largest winning", "greatest")
        worst = None if said else self.find("worst", "least profitable", "lowest", "weakest", "bottom", "least",
                                            "biggest losing", "largest losing", "biggest loss", "biggest losses",
                                            "largest loss", "largest losses")
        big = None if said else self.find("biggest", "largest", "huge", "big", "biggest ever", "smallest", "tiniest")

        def of_trades(at: int) -> bool:
            """'biggest losing' says which trades, unless it is about a day, week… ("biggest losing day" is the day
            with the lowest net, its winning trades counted too)."""
            return not self.q.split or any(y in ("trade", "trades") for y in w[at + 1:at + 4])
        if said:
            pass
        elif worst is not None and (best is None or worst < best):
            self.q.best, self.q.word = False, w[worst]
            if w[worst] in ("biggest", "largest") and not any(f.kind == "outcome" for f in self.q.filters) \
                    and of_trades(worst):
                self.add("outcome", "losses", lambda t: t.is_loss)
        elif best is not None:
            self.q.best, self.q.word = True, w[best]
            if w[best] in ("biggest", "largest") and not any(f.kind == "outcome" for f in self.q.filters) \
                    and of_trades(best):
                self.add("outcome", "wins", lambda t: t.is_win)
        elif big is not None:
            outcome = [f for f in self.q.filters if f.kind == "outcome"]
            self.q.word = w[big]
            if w[big] in ("smallest", "tiniest"):
                # "smallest loss" / "smallest win": the one nearest to zero. A bare "win" or "loss" says which.
                self.q.best, self.q.smallest = False, True
                if not outcome and not self.q.split:
                    for i, y in enumerate(w):
                        if i not in self.q.used and y in ("win", "winning", "winner"):
                            self.last = i
                            self.q.used.add(i)
                            self.add("outcome", "wins", lambda t: t.is_win)
                            break
                        if i not in self.q.used and y in ("loss", "losing", "loser"):
                            self.last = i
                            self.q.used.add(i)
                            self.add("outcome", "losses", lambda t: t.is_loss)
                            break
            else:       # "biggest losses", "biggest losing day": the lowest first
                self.q.best = not ((outcome and outcome[0].label == "losses") or self.q.group_outcome == "loss")
        if self.q.best is not None and not self.q.split and self.has("when", "what time", "what times"):
            self.q.split = "hour"           # "when do I trade best"
        # "do I trade more on mondays or fridays", "do I trade gold more than nasdaq": how often, compared
        for i, x in enumerate(w):
            if x not in ("more", "less") or i in self.q.used or self.q.measure not in ("", "count") or \
                    w[i + 1:i + 2] in (["money"], ["profit"]):
                continue
            v = next((k for k in (i - 1, i - 2) if k >= 0 and k not in self.q.used and w[k] in COUNT_VERBS
                      and all(w[y] == "the" or y in self.q.used for y in range(k + 1, i))), None)
            if v is not None:
                self.q.used.update({v, i})
                self.q.measure, self.q.measures = "count", ["count"]
        if said and self.q.measure == "count" and not self.q.split:
            # "what do I trade the most" asks which symbol, "what do I use the most" which strategy. A ranking by count
            # with nothing to rank is not a list of best trades: the answer says what to add.
            self.q.split = COUNT_VERBS.get(counted_by, "")
            if not self.q.split:
                self.q.unclear.append("I can't tell what to count by. Say which, as in “which symbol do I trade the "
                                      "most”, “which strategy do I use the most” or “which day has the most trades”.")
        if self.q.shape == "streak":
            self.q.measure, self.q.measures = "", []
        elif self.q.measure == "duration" and not self.q.split and any(x in w for x in ("longest", "shortest")) \
                and not any(x in w for x in ("average", "avg", "mean")):
            self.q.best = "shortest" not in w   # "longest trade": a list by time held
        if self.q.best is not None and self.q.split:
            self.q.shape = "extreme"
        elif self.q.best is not None and not self.q.shape:
            self.q.shape = "list"
        if (recent is not None or self.has("last", "latest", "recent", "newest", "previous", "first", "oldest",
                                           "earliest")) and self.q.shape in ("", "summary"):
            self.q.shape = "last"
            if any(w[i] in ("first", "oldest", "earliest") for i in self.q.used) or (
                    recent is not None and w[recent] == "least"):
                self.q.best = None
                self.q.by_r = False
                self.q.streak = "first"

    def read_limit(self):
        w = self.w
        for i, word in enumerate(w):
            n = NUMBER_WORDS.get(word) if word in NUMBER_WORDS else int(word) if word.isdigit() and len(word) <= 3 else None
            if n is None or i in self.q.used:
                continue
            nxt = w[i + 1] if i + 1 < len(w) else ""
            before = w[i - 1] if i else ""
            if before in ("top", "bottom", "last", "first", "latest", "worst", "best", "biggest", "largest") or nxt in (
                    "biggest", "largest", "worst", "best", "trades", "trade", "losers", "winners", "losses", "wins",
                    "losing", "winning", "most", "last", "latest", "recent", "smallest", "tiniest", "longest",
                    "shortest", "first", "oldest", "earliest", "newest", "highest", "lowest", "widest", "tightest"):
                self.q.limit = max(1, min(n, 200))
                self.q.used.add(i)
                return
        if self.has("all of them", "every one", "all trades", "every trade", "all my trades"):
            self.q.limit = 10 ** 6


def _day(d: date) -> str:
    return f"{d.day} {d:%b %Y}"


def _mon(month: int) -> str:
    return f"{date(2000, month, 1):%b}"


def _day_of_month(today: date, day: int) -> date | None:
    """Day `day` of this month, or of the month before when it is still to come ("the 20th" on 9 December is 20
    November, "the 31st" the latest month that has one); None when it isn't a day of any month."""
    y, m = today.year, today.month
    for _ in range(12):
        try:
            d = date(y, m, day)
        except ValueError:
            d = None
        if d and d <= today:
            return d
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return None


def _month_end(first: date) -> date:
    return (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def _tag_names(name: str) -> list[str]:
    """The ways a tag's name may be said: "revenge trade", "revenge trades", …"""
    return [name, name + "s", name.rstrip("s"), name.removesuffix(" trade") + " trades"]


def _part_said(word: str, part: str) -> bool:
    """Whether `word` says a tag's word `part`: the word itself, one or many ("trade", "trades"), another form of its
    verb ("holding" for "held"), or the short form of a joined word ("stop" or "stops" for "stop loss")."""
    if word == part or word in SAID_AS.get(part, ()) or word in VERB_FORMS.get(part, ()):
        return True
    return len(word) >= 3 and len(part) >= 3 and (
        word in (part + "s", part + "es") or part in (word + "s", word + "es"))


def _when(label: str, first: date, last: date, pos: int, unit: str = "") -> _Filter:
    a, b = first.isoformat(), last.isoformat()
    return _Filter("when", label, lambda t: a <= t.trade_date <= b, pos, (first, last), unit)


def _said_once(whens: list[_Filter]) -> list[_Filter]:
    """Times set against each other, and one more said once that every one of them starts in ("november vs december
    this year", "the 1st vs the 3rd this month"): that one narrows each compared time instead of being a
    side of its own. Its year has already moved them ("november vs december last year")."""
    if len(whens) < 3:
        return whens
    for outer in sorted(whens, key=lambda f: f.span[1] - f.span[0], reverse=True):
        others = [f for f in whens if f is not outer]
        if all(outer.span[0] <= f.span[0] <= outer.span[1] for f in others):
            narrowed = []
            for f in others:
                a, b = max(f.span[0], outer.span[0]), min(f.span[1], outer.span[1])
                # a year only cuts a month at today; any other cut is shown
                label = f.label if (a, b) == f.span or outer.unit == "year" else f"{_day(a)} to {_day(b)}"
                narrowed.append(_when(label, a, b, f.pos, f.unit))
            return narrowed
    return whens


def _narrow_times(filters: list[_Filter], words: list[str]) -> list[_Filter]:
    """Two times said together narrow each other ("november this year", "last year in march") unless they were
    set against each other ("this month vs last month") or don't overlap: those are a comparison."""
    whens = [f for f in filters if f.kind == "when"]
    if len(whens) < 2 or any(f.span is None for f in whens):
        return filters
    years = [f for f in whens if f.unit == "year"]
    implied = [f for f in whens if f.implied]
    if len(years) > 1 and len(implied) == 1 and len(whens) == len(years) + 1:
        # "november this year vs last year": November of each year, compared
        f, moved = implied[0], []
        for y in years:
            try:
                first, last = f.span[0].replace(year=y.span[0].year), f.span[1].replace(year=y.span[0].year)
            except ValueError:     # 29 February
                return filters
            last = min(last, y.span[1])         # this year's November only runs to today
            label = f"{first:%B %Y}" if f.unit == "month" else _day(first)
            moved.append(_when(label, first, last, y.pos, f.unit))
        return [x for x in filters if x.kind != "when"] + moved
    if len(years) == 1:     # "march" said with "last year" is March of that year
        year = years[0].span[0].year
        for n, f in enumerate(whens):
            if f.implied and f.span[0].year != year:
                try:
                    first, last = f.span[0].replace(year=year), f.span[1].replace(year=year)
                except ValueError:     # 29 February
                    continue
                label = f"{first:%B %Y}" if f.unit == "month" else _day(first)
                whens[n] = _when(label, first, last, f.pos, f.unit)
    first, last = max(f.span[0] for f in whens), min(f.span[1] for f in whens)
    if first > last or COMPARE_WORDS & set(words):
        return [f for f in filters if f.kind != "when"] + _said_once(whens)
    narrowest = min(whens, key=lambda f: (f.span[1] - f.span[0], f.pos))
    label = narrowest.label if narrowest.span == (first, last) else f"{_day(first)} to {_day(last)}"
    return [f for f in filters if f.kind != "when"] + [_when(label, first, last, narrowest.pos, narrowest.unit)]


def _clock(word: str) -> int | None:
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?(am|pm)?", word)
    if not m or (m.group(2) is None and m.group(3) is None):
        return None
    h, minutes = int(m.group(1)), int(m.group(2) or 0)
    if m.group(3):
        if not 1 <= h <= 12:
            return None
        h = h % 12 + (12 if m.group(3) == "pm" else 0)
    if h > 23 or minutes > 59:
        return None
    return h * 60 + minutes


def _hhmm(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    suffix = "am" if h < 12 else "pm"
    return f"{h % 12 or 12}{f':{m:02d}' if m else ''} {suffix}"


def _in_minutes(t: Trade, start: int, end: int) -> bool:
    m = t.minutes
    if m is None:
        return False
    return start <= m < end if start < end else m >= start or m < end


def _root(symbol: str) -> str:
    """'MGCZ2026' or 'MGC1!' -> 'MGC'."""
    s = symbol.upper().rstrip("!").rstrip("0123456789")
    m = re.fullmatch(r"([A-Z0-9]{1,4}?)([FGHJKMNQUVXZ])(\d{1,4})?", symbol.upper())
    return m.group(1) if m and len(s) > 3 else s


def _side(t: Trade) -> str:
    return direction(t.entry_price, t.stop_price, t.opened)


# ---- working out the answer --------------------------------------------------------------------------------------

def _label(t: Trade, today: date) -> str:
    d = date.fromisoformat(t.trade_date)
    when = f"{d.day} {d:%b}" + (f" {d.year}" if d.year != today.year else "")
    side = _side(t).capitalize()
    return " · ".join(x for x in (when, t.symbol or "No symbol", side, "Open" if t.is_open else "") if x)


def trade_row(t: Trade, today: date, extra: str = "") -> TradeRow:
    """An open trade's P/L is a placeholder: the row says it is open, so it is never read as a $0 break-even."""
    return TradeRow(t.id, _label(t, today), t.pnl, t.r_multiple, extra, t.is_open)


def _chrono(t: Trade):
    return t.trade_date, t.trade_time or "", t.id or 0


def _duration(minutes: int | None) -> str:
    if minutes is None:
        return "—"
    h, m = divmod(minutes, 60)
    return f"{h} h {m} min" if h else f"{m} min"


def _pct(v: float | None) -> str:
    return "—" if v is None else f"{v * 100:.0f}%"


def _r(v: float | None) -> str:
    return "—" if v is None else f"{v:+.2f}R".replace("-", "−")


def _value(measure: str, ts: list[Trade]) -> tuple[float | None, str]:
    """The figure asked for, over `ts`: (number to sort by, text)."""
    s, n = summarize(ts), report_numbers(ts)
    if measure == "win_rate":
        return s["win_rate"], _pct(s["win_rate"])
    if measure == "count":
        return float(len(ts)), f"{len(ts)} trade{'s' * (len(ts) != 1)}"
    if measure == "avg_r":
        return s["avg_r"], _r(s["avg_r"])
    if measure == "avg_win":
        wins = [t for t in ts if t.is_win]
        return (s["avg_win"], money(s["avg_win"])) if wins else (None, "no wins")
    if measure == "avg_loss":
        losses = [t for t in ts if t.is_loss]
        return (-s["avg_loss"], money(-s["avg_loss"])) if losses else (None, "no losses")
    if measure == "expectancy":
        return (s["expectancy"], money(s["expectancy"]) + " a trade") if ts else (None, "—")
    if measure == "profit_factor":
        pf = n["profit_factor"]
        return pf, "—" if pf is None else "no losses" if pf == float("inf") else f"{pf:.2f}"
    if measure == "avg_risk":
        return s["avg_risk"], "—" if s["avg_risk"] is None else money(s["avg_risk"], signed=False)
    if measure == "avg_rr":
        return s["avg_rr"], "—" if s["avg_rr"] is None else f"1 : {s['avg_rr']:.2f}"
    if measure == "avg_quality":
        return s["avg_quality"], "—" if s["avg_quality"] is None else f"{s['avg_quality']:.1f} stars"
    if measure == "duration":
        mins = [t.duration_minutes for t in ts if t.duration_minutes is not None]
        avg = sum(mins) / len(mins) if mins else None
        return avg, "—" if avg is None else _duration(round(avg))
    return s["net"], money(s["net"])


MEASURE_NAMES = {"net": "P/L", "win_rate": "win rate", "count": "number of trades", "avg_r": "average R",
                 "avg_win": "average win", "avg_loss": "average loss", "expectancy": "expectancy",
                 "profit_factor": "profit factor", "avg_risk": "average risk", "avg_rr": "average planned RR",
                 "avg_quality": "average rating", "duration": "average time in a trade"}
SPLIT_NAMES = {"weekday": "weekday", "hour": "hour", "day": "day", "week": "week", "month": "month", "year": "year",
               "symbol": "symbol", "strategy": "strategy", "session": "session", "account": "account",
               "side": "long or short", "mistake": "mistake", "exit": "how it ended", "rating": "rating"}


def _groups(kind: str, ts: list[Trade], j: Journal) -> list[tuple[str, list[Trade]]]:
    by: dict[str, list[Trade]] = {}
    order: dict[str, object] = {}

    def put(key: str, t: Trade, sort):
        by.setdefault(key, []).append(t)
        order.setdefault(key, sort)

    for t in ts:
        d = date.fromisoformat(t.trade_date)
        if kind == "weekday":
            put(WEEKDAYS[d.weekday()].capitalize(), t, d.weekday())
        elif kind == "hour":
            if t.hour is not None:
                put(f"{fmt_hour(t.hour)} – {fmt_hour((t.hour + 1) % 24)}", t, t.hour)
        elif kind == "day":
            put(_day(d), t, d)
        elif kind == "week":
            start = d - timedelta(days=d.weekday())
            put(f"Week of {_day(start)}", t, start)
        elif kind == "month":
            put(f"{d:%B %Y}", t, (d.year, d.month))
        elif kind == "year":
            put(str(d.year), t, d.year)
        elif kind == "symbol":
            put(t.symbol or "No symbol", t, t.symbol or "~")
        elif kind == "strategy":
            name = (f"{OTHER_STRATEGY} · {t.strategy_other}" if t.strategy == OTHER_STRATEGY and t.strategy_other
                    else t.strategy or NO_STRATEGY)
            put(name, t, (name == NO_STRATEGY, name.lower()))
        elif kind == "session":
            for s in t.sessions or ["No time logged"]:
                put(s, t, SESSIONS.index(s) if s in SESSIONS else 99)
        elif kind == "account":
            put(t.account_name or "No account", t, (t.account_name or "~").lower())
        elif kind == "side":
            side = _side(t)
            put(side.capitalize() if side else "Side not known", t, ("long", "short").index(side) if side else 9)
        elif kind == "mistake":
            names = [j.tags[i].name for i in t.tag_ids if i in j.tags and is_mistake(j.tags[i])]
            for name in names or ["No mistake"]:
                put(name, t, (not names, name.lower()))
        elif kind == "exit":
            name = EXIT_OUTCOMES.get(t.exit_outcome, "Not said")
            put(name, t, list(EXIT_OUTCOMES).index(t.exit_outcome) if t.exit_outcome in EXIT_OUTCOMES else 9)
        elif kind == "rating":
            put(f"{t.quality:g} stars" if t.quality else "Not rated", t, -t.quality if t.quality else 9)
    return sorted(by.items(), key=lambda kv: order[kv[0]])


def _group_row(label: str, ts: list[Trade], measure: str) -> GroupRow:
    s = summarize(ts)
    return GroupRow(label, len(ts), s["win_rate"], s["net"], s["avg_r"], _value(measure or "net", ts)[1],
                    tuple(t.id for t in sorted(ts, key=_chrono, reverse=True)))


def _summary_text(ts: list[Trade]) -> str:
    s = summarize(ts)
    wins, losses = sum(t.is_win for t in ts), sum(t.is_loss for t in ts)
    be = len(ts) - wins - losses
    parts = [f"{len(ts)} trade{'s' * (len(ts) != 1)}: {wins} win{'s' * (wins != 1)}, {losses} "
             f"loss{'es' * (losses != 1)}" + (f", {be} break-even" if be else ""),
             f"win rate {_pct(s['win_rate'])}", f"net {money(s['net'])}"]
    if s["avg_r"] is not None:
        parts.append(f"average {_r(s['avg_r'])}")
    return " · ".join(parts) + "."


def _streaks(ts: list[Trade], want: str) -> list[tuple[str, list[Trade]]]:
    """Every run of wins or of losses, in date order. A break-even trade ends a run."""
    runs, current, kind = [], [], ""
    for t in sorted(ts, key=_chrono):
        k = "win" if t.is_win else "loss" if t.is_loss else ""
        if k and k == kind:
            current.append(t)
        else:
            if current:
                runs.append((kind, current))
            current, kind = ([t], k) if k else ([], "")
    if current:
        runs.append((kind, current))
    return [r for r in runs if want in ("both", r[0])]


SUGGESTIONS = [
    "Biggest losing trades this month", "Best trades this year", "Worst day", "Best day of the week",
    "Win rate by symbol", "Which strategy makes the most money?", "How much have I lost when I broke my rules?",
    "Longest losing streak", "Best time of day", "Longs vs shorts", "Average R on Fridays", "My last 10 trades",
]


def _results(kind: str, n: int) -> str:
    return f"{n} {'win' if kind == 'win' else 'loss'}{('es' if kind == 'loss' else 's') * (n != 1)}"


def _not_used(ignored: list[str]) -> str:
    why = any(w in ("why", "should", "improve", "reason", "reasons", "because", "fix", "advice") for w in ignored)
    said = {joined: " ".join(pair) for pair, joined in COMPOUNDS.items() if pair[0] != "profit"}
    return ("Not used: " + ", ".join(f"“{said.get(w, w)}”" for w in dict.fromkeys(ignored)) + "." +
            (" I can't tell you why or what to do, only what your trades show." if why else ""))


def answer(question: str, j: Journal) -> Answer:
    if not question.strip():
        return Answer(False, "Type a question about your trades, or pick one below.")
    q = _Reader(question, j).read()
    # Every word that meant nothing is named, numbers too ("after 100"): nothing is dropped without a word.
    ignored = [w for i, w in enumerate(q.words)
               if i not in q.used and w not in FILLER and not re.fullmatch(r"[^a-z0-9]+", w)]
    understood = bool(q.filters or q.measure or q.shape or q.split or q.unclear)
    if not understood and q.used:
        # Words were read but none of them asked for anything ("since the start", "all time", "closed trades"):
        # those words cover every trade, so the answer is a summary of them all, and says so.
        q.shape, understood = "summary", True
    if not understood:      # the words it couldn't use are named, so it is plain what it didn't read
        unread = ignored or [w for w in q.words if not re.fullmatch(r"[^a-z0-9]+", w)]
        return Answer(False, "I couldn't work out what to look for in that. These are the kinds of questions I can "
                             "answer, and any of them can be narrowed down by time, symbol, side, strategy, session, "
                             "account, rules or tags:", notes=[_not_used(unread)] if unread else [])
    q.filters = _narrow_times(q.filters, q.words)
    pool = [t for t in j.trades if q.open_too or not t.is_open]
    # Two filters of one kind ("gold vs nasdaq", "fridays or mondays", "rules followed vs broken") make a comparison.
    kinds: dict[str, list[_Filter]] = {}
    for f in q.filters:
        kinds.setdefault(f.kind, []).append(f)
    compare = next((sorted(fs, key=lambda f: f.pos) for k, fs in kinds.items() if len(fs) > 1 and k != "open"), None)
    fixed = [f for f in q.filters if not compare or f not in compare]
    ts = [t for t in pool if all(f.test(t) for f in fixed)]
    read = [f.label for f in fixed] or ["all your trades"]
    if not any(f.kind == "when" for f in fixed) and not (compare and compare[0].kind == "when"):
        read.append("all time")
    if not any(f.kind == "account" for f in fixed) and len(j.accounts) > 1:
        read.append("all accounts")
    out = Answer(True)
    measure = q.measure
    out.measure_name = MEASURE_NAMES[measure or "net"].capitalize()
    if compare:
        read.append(" vs ".join(f.label for f in compare))
    if q.group_outcome and q.split in ("day", "week", "month"):     # "losing days", "winning vs losing weeks"
        read.append({"loss": "losing", "win": "winning", "both": "winning vs losing"}[q.group_outcome] +
                    f" {q.split}s")
    out.read_as = " · ".join(read + [("risk taken" if m == "avg_risk" and q.shape == "list" else MEASURE_NAMES[m])
                                     for m in q.measures])
    out.notes.extend(dict.fromkeys(q.notes))
    if ignored:
        out.notes.append(_not_used(ignored))
    if q.unclear:       # a date that could be read two ways: no answer over the wrong trades
        out.text = " ".join(q.unclear)
        return out
    if not ts:
        out.text = "No trades match that." if pool else "There are no trades in the journal yet."
        return out
    today = j.today

    # An open trade has no result yet: it is shown as open and left out of every figure.
    still_open = [t for t in ts if t.is_open]
    if still_open:
        n = len(still_open)
        if n == len(ts) and not compare:
            out.text = (f"{n} open trade{'s' * (n != 1)}, still running: no result yet, so "
                        f"{'it is' if n == 1 else 'they are'} left out of every figure.")
            order = sorted(still_open, key=_chrono, reverse=True)
            out.trades = [trade_row(t, today) for t in order[:MAX_LISTED]]
            out.more = len(order) - len(out.trades)
            return out
        ts = [t for t in ts if not t.is_open]
        out.notes.append(f"{n} open trade{'s' * (n != 1)} left out: no result yet.")

    if compare:
        return _answer_compared(out, compare, ts, measure)
    if q.shape == "streak":
        return _answer_streak(out, q, ts, today)
    if q.shape in ("split", "extreme") and q.split:
        return _answer_by_group(out, q, ts, j, measure, fixed)
    if q.shape in ("list", "last", "summary") or (q.shape == "" and not measure):
        return _answer_listed(out, q, ts, measure, fixed, today)
    return _answer_figure(out, q, ts, measure, today)


def _answer_compared(out: Answer, compare: list[_Filter], ts: list[Trade], measure: str) -> Answer:
    """Two filters of one kind ("gold vs nasdaq"): a row for each, and which comes out ahead."""
    rows = []
    for f in compare:
        group = [t for t in ts if f.test(t)]
        rows.append(_group_row(f.label[:1].upper() + f.label[1:], group, measure))
    out.groups, out.group_title = rows, "Compared"
    vals = [(_value(measure or "net", [t for t in ts if f.test(t)])[0], r) for f, r in zip(compare, rows)]
    known = [(v, r) for v, r in vals if v is not None and r.trades]
    name = MEASURE_NAMES[measure or "net"]
    if len(known) >= 2:
        top = max(known, key=lambda x: x[0])
        low = min(known, key=lambda x: x[0])
        better = "longer" if measure == "duration" else "more" if measure == "count" else "higher" if measure in (
            "win_rate", "avg_r", "profit_factor", "avg_rr", "avg_quality", "avg_risk") else "better"
        verdict = (f"{top[1].label} has more trades." if measure == "count" else
                   f"{top[1].label} has the {better} {name}.")
        out.text = (f"{top[1].label}: {top[1].value} against {low[1].label}: {low[1].value}. {verdict}"
                    if top[0] != low[0] else
                    f"Both come to {top[1].value} for {name}.")
    else:
        out.text = f"There aren't enough trades on both sides to compare their {name}."
    out.notes.append("Click a row to see its trades.")
    return out


def _answer_streak(out: Answer, q: _Query, ts: list[Trade], today: date) -> Answer:
    """A streak: "my longest losing streak", "am I on a streak now"."""
    runs = _streaks(ts, q.streak)
    if not runs:
        out.text = "No wins or losses to find a streak in."
        return out
    if any(w in q.words for w in ("current", "now", "currently")):
        latest = max(ts, key=_chrono)
        if not (latest.is_win or latest.is_loss):
            # The latest trade broke even, so whatever run came before it is over.
            when = _day(date.fromisoformat(latest.trade_date))
            out.text = (f"You're not on a streak: your latest trade, on {when}, was a break-even, and a "
                        f"break-even ends a streak.")
            before = _streaks(ts, "both")
            if before:
                kind, run = before[-1]
                out.text += f" Before it you had {_results(kind, len(run))} in a row."
            out.trades = [trade_row(latest, today)]
            return out
        kind, run = _streaks(ts, "both")[-1]
        out.text = f"You're on {_results(kind, len(run))} in a row."
    else:
        kind, run = max(runs, key=lambda r: (len(r[1]), _chrono(r[1][-1])))
        word = {"win": "winning", "loss": "losing"}[kind]
        out.text = (f"Your longest {word} streak was {len(run)} trade{'s' * (len(run) != 1)} in a row, from "
                    f"{_day(date.fromisoformat(run[0].trade_date))} to {_day(date.fromisoformat(run[-1].trade_date))}"
                    f", {money(sum(t.pnl for t in run))} in all.")
    out.notes.append("A break-even trade ends a streak.")
    out.trades = [trade_row(t, today) for t in run][:MAX_LISTED]
    out.more = max(0, len(run) - MAX_LISTED)
    return out


def _answer_by_group(out: Answer, q: _Query, ts: list[Trade], j: Journal, measure: str, fixed: list[_Filter]) -> Answer:
    """Split by day, symbol, strategy…: a row for each ("by weekday"), the best or worst one ("my worst day"), or
    only the winning or losing ones ("losing days")."""
    groups = _groups(q.split, ts, j)
    unit = SPLIT_NAMES[q.split]
    if q.group_outcome == "both" and groups:    # "winning vs losing days": the two kinds of day side by side
        sides = [("winning", [g for _, g in groups if sum(t.pnl for t in g) > 0]),
                 ("losing", [g for _, g in groups if sum(t.pnl for t in g) < 0])]
        out.groups = [_group_row(f"{kind.capitalize()} {unit}s", [t for g in gs for t in g], measure)
                      for kind, gs in sides]
        out.group_title = "Compared"
        flat = len(groups) - len(sides[0][1]) - len(sides[1][1])
        said = [f"{len(gs)} {kind} {unit}{'s' * (len(gs) != 1)}" + (
            f": {row.value}" if measure != "count" and gs else "") for (kind, gs), row in zip(sides, out.groups)]
        out.text = (f"{said[0]} against {said[1]}, out of {len(groups)} {unit}{'s' * (len(groups) != 1)} with "
                    f"trades." + (f" {flat} came to exactly zero." if flat else ""))
        out.notes.append("Click a row to see its trades.")
        return out
    if q.group_outcome:     # "losing days": the days whose net is below zero, every trade of the day counted
        with_trades = len(groups)
        groups = [(label, g) for label, g in groups
                  if (sum(t.pnl for t in g) < 0 if q.group_outcome == "loss" else sum(t.pnl for t in g) > 0)]
        kind_word = "losing" if q.group_outcome == "loss" else "winning"
        if not groups:
            out.text = f"No {kind_word} {unit}s: none of the {with_trades} {unit}s with trades netted " \
                       f"{'below' if q.group_outcome == 'loss' else 'above'} zero."
            return out
    if not groups:
        out.text = f"None of these trades has a {unit} to split by."
        return out
    rows = [_group_row(label, g, measure) for label, g in groups]
    out.group_title = f"By {unit}"
    name = MEASURE_NAMES[measure or "net"]
    if q.shape == "extreme":
        # A group of trades without one ("No mistake", "No time logged") is no answer to "which … is worst".
        sortable = [(v, r) for (label, g), r in zip(groups, rows)
                    if (v := _value(measure or "net", g)[0]) is not None
                    and not label.startswith(("No ", "Not ", "Side not"))]
        if not sortable:
            out.text = f"None of these trades has a {name} to compare."
            return out
        size: Callable[[float], float] = lambda v: v  # noqa: E731
        high_first = bool(q.best)
        word = "best" if q.best else "worst"
        if measure in ("count",):
            word = "most" if q.best else "fewest"
        elif measure in ("duration", "avg_risk", "avg_rr"):
            word = "highest" if q.best else "lowest"
        if q.smallest:      # "smallest …": nearest to zero
            size, high_first, word = abs, False, "smallest"
        elif measure == "avg_loss" and q.word in ("biggest", "largest", "highest", "most", "greatest", "top",
                                                  "huge", "big"):
            high_first, word = False, "biggest"     # a loss is below zero: the biggest is the lowest number
        elif measure == "avg_loss" and q.word in ("lowest", "least"):
            high_first, word = True, "smallest"
        pick_v, pick = (max if high_first else min)(sortable, key=lambda x: size(x[0]))
        if measure == "count":      # "the day with the most losing trades is 6 Nov 2026: 2 trades."
            noun = ("losing trades" if any(f.label == "losses" for f in fixed) else
                    "winning trades" if any(f.label == "wins" for f in fixed) else "trades")
            out.text = f"The {unit} with the {word} {noun} is {pick.label}: {pick.value}."
        else:
            out.text = (f"Your {word} {unit} for {name} is {pick.label}: {pick.value} over "
                        f"{pick.trades} trade{'s' * (pick.trades != 1)}.")
        tied = [r.label for v, r in sortable if r is not pick and size(v) == size(pick_v)]
        if tied:
            out.text += f" Tied with {', '.join(tied)}."
        if pick.trades < 5:
            out.notes.append("That's only a few trades, so it may not mean much yet.")
        order = sorted(sortable, key=lambda x: size(x[0]), reverse=high_first)
        out.groups = [r for _, r in order]
    elif q.group_outcome:
        out.groups = rows
        kind_word = "losing" if q.group_outcome == "loss" else "winning"
        out.text = (f"{len(rows)} {kind_word} {unit}{'s' * (len(rows) != 1)}, out of {with_trades} {unit}"
                    f"{'s' * (with_trades != 1)} with trades: {money(sum(r.net for r in rows))} in all.")
    else:
        out.groups = rows
        out.text = f"Your {name} by {unit}, over {len(ts)} trade{'s' * (len(ts) != 1)}."
        if measure == "count":
            out.text += f" On average {len(ts) / len(rows):.1f} a {unit}, counting only those with trades."
    out.notes.append("Click a row to see its trades.")
    return out


def _answer_listed(out: Answer, q: _Query, ts: list[Trade], measure: str, fixed: list[_Filter], today: date) -> Answer:
    """Trades listed: the best or worst ("my 3 biggest losses"), the last or first ("my last win"), or a summary."""
    # "trade", "loss" or "win" and no plural: one trade is asked for ("what's my best trade", "my last trade")
    single = not q.limit and any(w in q.words for w in ("trade", "loss", "win", "loser", "winner", "stop",
                                                        "stop-loss")) and not any(
        w in q.words for w in ("trades", "losses", "wins", "losers", "winners", "stops", "stop-losses"))
    if q.shape == "list":
        if measure == "duration":
            timed = [t for t in ts if t.duration_minutes is not None]
            key = lambda t: t.duration_minutes  # noqa: E731
            order = sorted(timed, key=key, reverse=bool(q.best) or "longest" in q.words)
            if "shortest" in q.words:
                order = sorted(timed, key=key)
            extra = lambda t: _duration(t.duration_minutes)  # noqa: E731
        elif measure == "avg_risk":         # "my biggest stop loss": by the risk taken, most first
            order = sorted([t for t in ts if t.risk_amount], key=lambda t: (t.risk_amount, _chrono(t)),
                           reverse=bool(q.best))
            extra = lambda t: money(t.risk_amount, signed=False) + " risk"  # noqa: E731
        elif q.by_r:
            order = sorted([t for t in ts if t.r_multiple is not None], key=lambda t: t.r_multiple,
                           reverse=bool(q.best))
            extra = lambda t: ""  # noqa: E731
        elif q.smallest:
            # "Smallest loss": the loss nearest to zero (a win or loss that is, not a break-even).
            order = sorted([t for t in ts if t.pnl != 0], key=lambda t: (abs(t.pnl), _chrono(t)))
            extra = lambda t: ""  # noqa: E731
        else:
            # "Best trades" are winners and "worst trades" losers, whatever else the question says.
            signed = [t for t in ts if (t.pnl > 0 if q.best else t.pnl < 0)]
            order = sorted(signed, key=lambda t: (t.pnl, _chrono(t)), reverse=bool(q.best))
            extra = lambda t: ""  # noqa: E731
        limit = q.limit or (1 if single else 5)
        shown = order[:limit]
        if not shown:
            out.text = "No trades match that."
            return out
        what = ("longest" if measure == "duration" and "shortest" not in q.words else "shortest" if measure ==
                "duration" else "best" if q.best else "worst")
        if measure == "avg_risk":
            what = f"{q.word} stop"
            out.text = (f"Your trade with the {what}. Click to open it." if len(shown) == 1 else
                        f"Your {len(shown)} trades with the {what}s. Click one to open it.")
            out.trades = [trade_row(t, today, extra(t)) for t in shown]
            return out
        if q.smallest and measure != "duration":
            what = "smallest" + (" losing" if any(f.label == "losses" for f in fixed) else
                                 " winning" if any(f.label == "wins" for f in fixed) else "")
        elif any(f.label == "losses" for f in fixed) and not q.best:
            what = "biggest losing"
        elif any(f.label == "wins" for f in fixed) and q.best:
            what = "biggest winning"
        out.text = ((f"Your {what} trade" if len(shown) == 1 else f"Your {len(shown)} {what} trades") +
                    (" in R" if q.by_r else "") + ". Click to open it." if len(shown) == 1 else
                    (f"Your {len(shown)} {what} trades" + (" in R" if q.by_r else "") + ". Click one to open it."))
        part = sum(t.pnl for t in shown)
        total = sum(t.pnl for t in ts)
        out.notes.append(f"Together {money(part)}" + (
            f", out of {money(total)} for all {len(ts)} trades that match." if len(ts) > len(shown) else "."))
        out.trades = [trade_row(t, today, extra(t)) for t in shown]
        return out
    newest = q.streak != "first"
    order = sorted(ts, key=_chrono, reverse=newest)
    one = q.shape == "last" and single
    limit = q.limit or (1 if one else 10 if q.shape == "last" else MAX_LISTED)
    shown = order[:limit]
    if one:
        t = shown[0]
        noun = ("win" if any(f.label == "wins" for f in fixed) else
                "loss" if any(f.label == "losses" for f in fixed) else "trade")       # "my last win"
        out.text = (f"Your {'last' if newest else 'first'} {noun} was on {_day(date.fromisoformat(t.trade_date))}: "
                    f"{money(t.pnl)}" + (f", {_r(t.r_multiple)}" if t.r_multiple is not None else "") +
                    ". Click to open it.")
    else:
        out.text = (f"Your {'last' if newest else 'first'} {len(shown)} trade{'s' * (len(shown) != 1)}. "
                    if q.shape == "last" else "") + _summary_text(ts if q.shape != "last" else shown)
    out.trades = [trade_row(t, today) for t in shown]
    out.more = len(order) - len(shown)
    return out


def _answer_figure(out: Answer, q: _Query, ts: list[Trade], measure: str, today: date) -> Answer:
    """A figure: "how much…", "win rate on…", "average R…"."""
    value = _value(measure or "net", ts)[1]
    name = MEASURE_NAMES[measure or "net"]
    s = summarize(ts)
    if measure in ("", "net"):
        gross_win = sum(t.pnl for t in ts if t.pnl > 0)
        gross_loss = sum(t.pnl for t in ts if t.pnl < 0)
        out.text = (f"{money(s['net'])} over {len(ts)} trade{'s' * (len(ts) != 1)}: {money(gross_win)} won and "
                    f"{money(gross_loss)} lost.")
    elif measure == "count":
        out.text = f"{value}."
    elif len(q.measures) > 1:
        out.text = " · ".join(f"{MEASURE_NAMES[m][:1].upper() + MEASURE_NAMES[m][1:]}: {_value(m, ts)[1]}"
                              for m in q.measures) + f", over {len(ts)} trade{'s' * (len(ts) != 1)}."
    elif value == "—":
        out.text = f"None of these {len(ts)} trades has what's needed for the {name} (fill it in on the trade page)."
    else:
        out.text = f"{name[:1].upper() + name[1:]}: {value}, over {len(ts)} trade{'s' * (len(ts) != 1)}."
    out.notes.append(_summary_text(ts))
    order = sorted(ts, key=_chrono, reverse=True)
    out.trades = [trade_row(t, today, _duration(t.duration_minutes) if measure == "duration" else "")
                  for t in order[:MAX_LISTED]]
    out.more = len(order) - len(out.trades)
    return out
