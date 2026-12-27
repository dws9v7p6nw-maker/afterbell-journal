"""SQLite storage for trades, tags and screenshots."""
from __future__ import annotations

import csv
import json
import math
import os
import re
import shutil
import sqlite3
import uuid
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from pathlib import Path

import contracts
import home_zone
import recovery
import tracking
from app_log import log, log_error
from config import (
    DATA_DIR, DB_PATH, DEFAULT_ACCOUNTS, DEFAULT_SYMBOLS, DEFAULT_TAGS, DEFAULT_TIMEFRAMES, EXIT_OUTCOMES,
    OTHER_STRATEGY, SHOTS_DIR, fmt_time, missed_r, sessions_for,
)
from questions import Question, answered_lines

SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date     TEXT    NOT NULL,
    trade_time     TEXT    NOT NULL DEFAULT '',  -- entry time, HH:MM
    exit_time      TEXT    NOT NULL DEFAULT '',
    needs_review   INTEGER NOT NULL DEFAULT 0,
    account_id     INTEGER REFERENCES accounts (id),
    risk_amount    REAL,
    symbol         TEXT    NOT NULL DEFAULT '',
    contract       TEXT    NOT NULL DEFAULT '',  -- exact futures contract, e.g. 'MGCZ2026' ('' = not worked out)
    strategy       TEXT    NOT NULL DEFAULT '',
    strategy_other TEXT    NOT NULL DEFAULT '',
    outcome        TEXT    NOT NULL CHECK (outcome IN ('win', 'loss')),
    breakeven      INTEGER NOT NULL DEFAULT 0,  -- 1 = breakeven (outcome column is kept as 'win')
    amount         REAL    NOT NULL DEFAULT 0,
    exit_outcome   TEXT    NOT NULL DEFAULT '',  -- 'tp' / 'sl' / 'manual' / 'be', or '' (result picked by hand)
    exit_price     REAL,                         -- for 'manual' (closed manually)
    pnl_override   INTEGER NOT NULL DEFAULT 0,   -- 1 = P/L typed by hand instead of worked out
    entry_price    REAL,
    stop_price     REAL,
    target_price   REAL,
    take_profits   TEXT    NOT NULL DEFAULT '',  -- JSON list of every take-profit order, nearest first ('' = none)
    contracts      REAL,                         -- position size (contracts / units)
    rr             REAL,
    rr_manual      INTEGER NOT NULL DEFAULT 0,
    quality        REAL    NOT NULL DEFAULT 0,  -- 0.5 to 5 in half steps, 0 = not rated
    reduced_risk   INTEGER NOT NULL DEFAULT 0,
    rules_followed INTEGER,                      -- 1 yes, 0 no, NULL not answered
    notes          TEXT    NOT NULL DEFAULT '',
    other_reason   TEXT    NOT NULL DEFAULT '',
    screenshot     TEXT    NOT NULL DEFAULT '',
    is_open        INTEGER NOT NULL DEFAULT 0,   -- 1 = not closed yet: the result above is a placeholder
    created_at     TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    exit_days      INTEGER NOT NULL DEFAULT 0    -- days after trade_date it closed: 1 = next day, 0 = same day / not known
);
-- (exit_days is last because layout 2's step in MIGRATIONS adds it there: a new journal and an updated one are the same)
CREATE INDEX IF NOT EXISTS idx_trades_date ON trades (trade_date);

CREATE TABLE IF NOT EXISTS tags (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    category   TEXT    NOT NULL,
    grp        TEXT    NOT NULL DEFAULT '',
    name       TEXT    NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    active     INTEGER NOT NULL DEFAULT 1,
    UNIQUE (category, name)
);

CREATE TABLE IF NOT EXISTS symbols (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT    NOT NULL UNIQUE,
    sort_order INTEGER NOT NULL DEFAULT 0,
    active     INTEGER NOT NULL DEFAULT 1
);

-- The strategies you trade. A trade keeps the name, so renaming one here renames it there too.
CREATE TABLE IF NOT EXISTS strategies (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT    NOT NULL UNIQUE,
    sort_order INTEGER NOT NULL DEFAULT 0,
    active     INTEGER NOT NULL DEFAULT 1
);

-- Your own questions (questions.py): a strategy's checklist or, with no strategy, asked on every trade.
CREATE TABLE IF NOT EXISTS questions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_id INTEGER REFERENCES strategies (id),
    text        TEXT    NOT NULL,
    kind        TEXT    NOT NULL CHECK (kind IN ('yesno', 'rating', 'choice')),
    options     TEXT    NOT NULL DEFAULT '[]',   -- JSON list: the answers of a 'choice'
    sort_order  INTEGER NOT NULL DEFAULT 0,
    active      INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS accounts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT    NOT NULL UNIQUE,
    size       REAL    NOT NULL,                 -- 0 = not given
    sort_order INTEGER NOT NULL DEFAULT 0,
    active     INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trade_images (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_id   INTEGER NOT NULL REFERENCES trades (id) ON DELETE CASCADE,
    filename   TEXT    NOT NULL,
    timeframe  TEXT    NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_trade_images_trade ON trade_images (trade_id);

CREATE TABLE IF NOT EXISTS trade_tags (
    trade_id INTEGER NOT NULL REFERENCES trades (id) ON DELETE CASCADE,
    tag_id   INTEGER NOT NULL REFERENCES tags (id) ON DELETE CASCADE,
    PRIMARY KEY (trade_id, tag_id)
);

-- Partials: every exit of a trade that was closed in parts. The trade's amount is their total.
CREATE TABLE IF NOT EXISTS trade_exits (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_id   INTEGER NOT NULL REFERENCES trades (id) ON DELETE CASCADE,
    kind       TEXT    NOT NULL CHECK (kind IN ('partial', 'runner')),
    price      REAL,
    size       REAL,
    pnl        REAL    NOT NULL,              -- signed dollars
    pnl_typed  INTEGER NOT NULL DEFAULT 0,    -- 1 = typed by hand, 0 = worked out
    result     TEXT    NOT NULL DEFAULT '',   -- runner only: 'tp' / 'sl' / 'manual' / 'be'
    sort_order INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_trade_exits_trade ON trade_exits (trade_id);

-- Answers to your questions: one row per answered question, its id as the key (questions.py says what a value means).
-- A question you haven't answered simply has no row.
CREATE TABLE IF NOT EXISTS trade_checklist (
    trade_id INTEGER NOT NULL REFERENCES trades (id) ON DELETE CASCADE,
    key      TEXT    NOT NULL,
    value    INTEGER NOT NULL,
    PRIMARY KEY (trade_id, key)
);

-- Fills read from Orders screenshots, linked to the trade they were applied to.
-- Kept to the second, exactly as TradingView showed them (times converted to the journal's time). fill_key stops the
-- same fill being read twice. Editing the trade never touches these; deleting the trade removes them.
CREATE TABLE IF NOT EXISTS trade_fills (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_id  INTEGER NOT NULL REFERENCES trades (id) ON DELETE CASCADE,
    fill_key  TEXT    NOT NULL UNIQUE,
    symbol    TEXT    NOT NULL,
    side      TEXT    NOT NULL CHECK (side IN ('buy', 'sell')),
    qty       REAL    NOT NULL,
    price     REAL    NOT NULL,
    filled_at TEXT    NOT NULL,              -- the journal's time, 'YYYY-MM-DD HH:MM:SS'
    order_id  TEXT    NOT NULL DEFAULT '',
    synced_at TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_trade_fills_trade ON trade_fills (trade_id);

-- What each screenshot saw of your stop and limit orders (tracking.py): a row whenever one had changed since the last time.
-- TradingView only shows an order's last price, so this is how a moved stop is known. An open position has a row too
-- (kind 'entry'), from the first screenshot that saw it.
CREATE TABLE IF NOT EXISTS order_sightings (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    account    TEXT    NOT NULL DEFAULT '',
    contract   TEXT    NOT NULL,
    order_id   TEXT    NOT NULL DEFAULT '',  -- '' when the table shows no order numbers
    seen_at    TEXT    NOT NULL,             -- when the screenshot was made (the journal's time, like every time here)
    side       TEXT    NOT NULL,
    type       TEXT    NOT NULL DEFAULT '',
    kind       TEXT    NOT NULL,             -- 'stop' / 'limit' / 'entry'
    status     TEXT    NOT NULL DEFAULT '',
    price      REAL,
    qty        REAL,
    filled     REAL,
    updated_at TEXT,                         -- the row's own time
    position   TEXT    NOT NULL DEFAULT ''   -- the open position it protected then (fill_review.sighted_as)
);
CREATE INDEX IF NOT EXISTS idx_order_sightings ON order_sightings (account, contract, order_id, updated_at, price);
CREATE INDEX IF NOT EXISTS idx_order_sightings_position ON order_sightings (position);

-- The stops and targets a trade had.
CREATE TABLE IF NOT EXISTS trade_orders (
    trade_id   INTEGER NOT NULL REFERENCES trades (id) ON DELETE CASCADE,
    role       TEXT    NOT NULL CHECK (role IN ('initial_stop', 'final_stop', 'target')),
    sort_order INTEGER NOT NULL,
    price      REAL    NOT NULL,
    qty        REAL,
    filled     REAL,                         -- (targets) how much of it filled
    order_id   TEXT    NOT NULL DEFAULT '',
    PRIMARY KEY (trade_id, role, sort_order)
);

-- What each exit fill made. Named by the fill's key.
CREATE TABLE IF NOT EXISTS trade_exit_fills (
    trade_id   INTEGER NOT NULL REFERENCES trades (id) ON DELETE CASCADE,
    fill_key   TEXT    NOT NULL,
    price      REAL    NOT NULL,
    qty        REAL    NOT NULL,
    filled_at  TEXT    NOT NULL,
    pnl        REAL,                         -- dollars, before commissions
    r          REAL,                         -- NULL when the risk isn't known
    PRIMARY KEY (trade_id, fill_key)
);

-- How certain a worked-out value is, and where it came from. Also what the fill review or an import wrote on a trade (state
-- 'written', the field a column of trades), kept after it closes: a value that is something else by now was typed, and
-- is never replaced. State 'offered': such a column on a trade that was closed all along (Database.set_offered).
-- 'exit <fill key>' says what closed that exit (trade_exits.told), 'target <n>' that the target was cancelled early, or
-- that it can't be said; 'ending' is Trade.filled_ending.
CREATE TABLE IF NOT EXISTS trade_evidence (
    trade_id   INTEGER NOT NULL REFERENCES trades (id) ON DELETE CASCADE,
    field      TEXT    NOT NULL,             -- 'stop' / 'later stop <n>' / 'stop_moved' / 'risk' / 'target <n>' /
                                             -- 'exit <key>' / 'ending'
    value      REAL,
    method     TEXT    NOT NULL DEFAULT '',
    state      TEXT    NOT NULL DEFAULT '',  -- 'proved' / 'seen' / 'last price' / 'unclear' / 'written' / 'offered'
    since      TEXT,                         -- with `at`: it happened between the two
    at         TEXT,
    PRIMARY KEY (trade_id, field)
);

-- Prices found for a trade that its Orders table didn't give (recovery.py). One from a screenshot waits here until you
-- accept, change or dismiss it.
CREATE TABLE IF NOT EXISTS trade_readings (
    trade_id    INTEGER NOT NULL REFERENCES trades (id) ON DELETE CASCADE,
    field       TEXT    NOT NULL,             -- a price column of trades, or 'more_targets'
    price       REAL    NOT NULL,
    method      TEXT    NOT NULL,             -- 'screenshot' / 'order labels'
    qty         REAL,
    answer      TEXT    NOT NULL DEFAULT '',  -- '' = not answered yet / 'screenshot (confirmed)' / 'yours' / 'dismissed'
    pictures    TEXT    NOT NULL DEFAULT '',  -- the trade's screenshots that show it, with / between
    PRIMARY KEY (trade_id, field, price, method)
);

-- The screenshots whose prices were read, and how (on this PC).
CREATE TABLE IF NOT EXISTS picture_readings (
    filename    TEXT    NOT NULL,
    method      TEXT    NOT NULL,             -- 'screenshot'
    PRIMARY KEY (filename, method)
);

-- Missed reads: setups read but not taken. Kept apart from trades, so never in trade stats.
CREATE TABLE IF NOT EXISTS missed_reads (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    read_date    TEXT    NOT NULL,
    read_time    TEXT    NOT NULL DEFAULT '',
    symbol       TEXT    NOT NULL DEFAULT '',
    direction    TEXT    NOT NULL DEFAULT '',  -- 'long' / 'short'
    setup        TEXT    NOT NULL DEFAULT '',
    entry_price  REAL,
    stop_price   REAL,
    target_price REAL,
    partial_tp   REAL,                         -- optional planned partial take profit
    partial_pct  REAL,                         -- % closed at the partial; NULL = the default 50%
    outcome      TEXT    NOT NULL DEFAULT '',  -- a key of config.MISSED_OUTCOMES, or '' (not known yet)
    notes        TEXT    NOT NULL DEFAULT '',
    created_at   TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS missed_read_images (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    read_id    INTEGER NOT NULL REFERENCES missed_reads (id) ON DELETE CASCADE,
    filename   TEXT    NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0
);
"""

# A file name with no folder or drive in it, that Windows can make (not "..", "C:x", "a\b", "CON", nor one ending
# in a dot or space). Every screenshot name the journal stores is one (backup.py refuses a backup that has another).
FILE_NAME = re.compile(r'(?!(con|prn|aux|nul|com\d|lpt\d)(\.|$))[^<>:"/\\|?*\x00-\x1f]*[^<>:"/\\|?*\x00-\x1f. ]', re.I)


def plain_file_name(name) -> bool:
    """Whether `name` is only a file name (see FILE_NAME), so SHOTS_DIR / name stays in the screenshots folder."""
    return isinstance(name, str) and bool(FILE_NAME.fullmatch(name))


APP_ID = 0x52434A4C  # PRAGMA application_id of every journal this app makes ("RCJL")
SCHEMA_VERSION = 2  # the layout above. A change to it goes up by one, with its step in MIGRATIONS
# Version -> the statements that bring a journal of the version before up to it, run in order in one transaction.
# They run before SCHEMA does (an index in SCHEMA may need a column a step adds), with foreign keys off, as SQLite's
# own steps for changing a table say (a table rebuilt in a step must not take the rows of other tables with it).
# A step makes any new table it fills itself. Afterwards every table that was there must still be there with at least
# as many rows, unless its step names it in MIGRATION_DROPS, or nothing at all is changed (_migration_problem).
MIGRATIONS: dict[int, tuple[str, ...]] = {
    # 2: how many days after its entry date a trade was closed, so one held a day or more shows how long it really ran
    2: ("ALTER TABLE trades ADD COLUMN exit_days INTEGER NOT NULL DEFAULT 0",),
}
MIGRATION_DROPS: dict[int, tuple[str, ...]] = {}   # version -> tables its step removes or empties on purpose
BACKUP_DIR = DATA_DIR / "backups"
SHOT_BACKUP_DIR = BACKUP_DIR / "screenshots"
BACKUPS_KEPT = 14  # one automatic copy per day you open the app


@dataclass
class Tag:
    id: int
    category: str
    name: str
    active: bool = True
    grp: str = ""


@dataclass
class Strategy:
    id: int
    name: str
    active: bool = True


@dataclass
class Account:
    id: int
    name: str
    size: float  # 0 = not given
    active: bool = True


@dataclass
class TradeImage:
    filename: str
    timeframe: str = ""  # e.g. "15m", "4H", or any custom label


@dataclass
class TradeExit:
    """One exit of a trade closed in parts: a partial, or the runner (the final exit)."""
    kind: str  # "partial" or "runner"
    price: float | None = None
    size: float | None = None  # contracts / units
    pnl: float = 0.0  # signed dollars
    pnl_typed: bool = False  # typed by hand rather than worked out from price and size
    result: str = ""  # runner only: a key of config.EXIT_OUTCOMES


@dataclass
class MissedRead:
    """A setup you read but didn't take. Stored apart from trades — never in trade stats."""
    id: int | None = None
    read_date: str = field(default_factory=lambda: home_zone.today().isoformat())
    read_time: str = field(default_factory=lambda: home_zone.now().strftime("%H:%M"))
    symbol: str = ""
    direction: str = ""  # "long" / "short"
    setup: str = ""  # the name of one of your strategies, or ""
    entry_price: float | None = None
    stop_price: float | None = None
    target_price: float | None = None
    partial_tp: float | None = None  # optional planned partial take profit
    partial_pct: float | None = None  # % closed at the partial; None = config.DEFAULT_PARTIAL_PCT
    outcome: str = ""  # a key of config.MISSED_OUTCOMES, or "" until you know
    notes: str = ""
    images: list[str] = field(default_factory=list)  # screenshot filenames

    @property
    def r(self) -> float | None:
        return missed_r(self.outcome, self.entry_price, self.stop_price, self.target_price, self.partial_tp,
                        self.partial_pct)


@dataclass
class Trade:
    id: int | None = None
    account_id: int | None = None
    risk_amount: float | None = None  # dollars risked; the % is worked out from the account size
    trade_date: str = field(default_factory=lambda: home_zone.today().isoformat())
    # Entry time, "HH:MM" or "" if not logged. New trades start at the current time;
    # edit it to when the trade was actually taken (e.g. logging at the end of the day).
    # Stored in the trade_time column; it decides the session.
    trade_time: str = field(default_factory=lambda: home_zone.now().strftime("%H:%M"))
    exit_time: str = ""
    # How many days after trade_date it was closed: 1 = the next day. 0 = the same day, or not known (an exit time
    # earlier than the entry then still counts as the next day). An import that knows the exit's date sets it.
    exit_days: int = 0
    needs_review: bool = False
    symbol: str = ""
    # The exact futures contract ("MGCZ2026") that "View on chart" opens; "" = not worked out (continuous chart).
    contract: str = ""
    strategy: str = ""  # the name of one of your strategies, OTHER_STRATEGY, or ""
    strategy_other: str = ""
    outcome: str = "win"  # "win", "loss" or "breakeven"
    amount: float = 0.0
    exit_outcome: str = ""  # "tp" / "sl" / "manual" / "be" — sets P/L and result automatically
    exit_price: float | None = None
    pnl_override: bool = False  # P/L typed by hand rather than worked out from the outcome
    entry_price: float | None = None
    stop_price: float | None = None
    target_price: float | None = None
    contracts: float | None = None  # position size (contracts / units); the fill review fills it in
    rr: float | None = None  # planned risk-reward, worked out from prices or typed in
    rr_manual: bool = False
    quality: float = 0  # 0.5 to 5 in half steps, 0 = not rated
    reduced_risk: bool = False  # valid setup taken at smaller size
    rules_followed: bool | None = None  # None = not answered
    notes: str = ""
    other_reason: str = ""
    screenshot: str = ""  # the first image (kept for the gallery thumbnail and older code)
    tag_ids: set[int] = field(default_factory=set)
    images: list[TradeImage] = field(default_factory=list)  # every screenshot, each with a timeframe
    exits: list[TradeExit] = field(default_factory=list)  # partials + runner; empty = closed in one go
    # Answers to your questions: Question.key -> the number saved. Unanswered questions are absent.
    checklist: dict[str, int] = field(default_factory=dict)
    # Every take-profit order an import found, nearest first, the main one (target_price) included. Written
    # only by Database.set_take_profits, never by save_trade.
    take_profits: list[float] = field(default_factory=list)
    # Not closed yet: it has no result, and `outcome` and `amount` are placeholders. Only the fill review makes such a trade,
    # and only Database.close_trade closes it.
    is_open: bool = False
    # The side of its first fill ("buy" / "sell", "" without fills), read from trade_fills. Only for config.direction.
    opened: str = field(default="", compare=False)
    # Filled in from the accounts table when loaded; not stored on the trade itself.
    account_name: str = field(default="", compare=False)
    account_size: float | None = field(default=None, compare=False)
    # What its exit fills made, when they are kept, and how it ended as last filled in from them (closing.put_ending),
    # to know whether you changed it.
    fills_pnl: float | None = field(default=None, compare=False)
    filled_ending: str = field(default="", compare=False)
    # The columns the fill review or an import has filled in or offered before (Database.set_offered). One that is blank all
    # the same was left so by you.
    offered: frozenset[str] = field(default=frozenset(), compare=False)

    @property
    def pnl_typed(self) -> bool:
        """A P/L typed by hand. One kept with an Outcome because it is what the fills made is not."""
        return self.pnl_override and (self.fills_pnl is None or abs(self.fills_pnl - self.pnl) >= 0.005)

    @property
    def risk_pct(self) -> float | None:
        """Risk as a % of this trade's account size (read-only, derived)."""
        if self.risk_amount is None or not self.account_size:
            return None
        return self.risk_amount / self.account_size * 100

    @property
    def r_multiple(self) -> float | None:
        """Result in R: P&L ÷ dollars risked."""
        return self.pnl / self.risk_amount if self.risk_amount and not self.is_open else None

    @property
    def is_win(self) -> bool:
        return self.outcome == "win"

    @property
    def is_loss(self) -> bool:
        return self.outcome == "loss"

    @property
    def is_breakeven(self) -> bool:
        return self.outcome == "breakeven"

    @property
    def pnl(self) -> float:
        if self.is_breakeven:
            return 0.0
        return self.amount if self.is_win else -self.amount

    @property
    def year(self) -> int:
        return int(self.trade_date[:4])

    @property
    def month(self) -> int:
        return int(self.trade_date[5:7])

    @property
    def hour(self) -> int | None:
        return int(self.trade_time[:2]) if self.trade_time else None

    @property
    def minutes(self) -> int | None:
        return int(self.trade_time[:2]) * 60 + int(self.trade_time[3:5]) if self.trade_time else None

    @property
    def sessions(self) -> list[str]:
        return sessions_for(self.trade_time, self.trade_date)

    @property
    def times_label(self) -> str:
        """'9:30 am – 10:55 am', or just the entry time."""
        return " – ".join(fmt_time(x) for x in (self.trade_time, self.exit_time) if x)

    @property
    def duration_minutes(self) -> int | None:
        """Entry to exit, over as many days as it was held (exit_days). Without those, an exit earlier than the entry
        is taken as the next day."""
        if not self.trade_time or not self.exit_time:
            return None
        start = int(self.trade_time[:2]) * 60 + int(self.trade_time[3:5])
        end = int(self.exit_time[:2]) * 60 + int(self.exit_time[3:5])
        if self.exit_days > 0:
            return end - start + self.exit_days * 24 * 60
        return (end - start) % (24 * 60)

    @property
    def duration_label(self) -> str:
        return format_duration(self.duration_minutes)

    @property
    def strategy_label(self) -> str:
        if self.strategy == OTHER_STRATEGY:
            return self.strategy_other.strip() or OTHER_STRATEGY
        return self.strategy

    @property
    def screenshot_path(self) -> str:
        return str(SHOTS_DIR / self.screenshot) if self.screenshot else ""


CLOSED_MEANWHILE = "this trade has been closed or deleted since it was opened here, so nothing was saved on it"
# A trade that is gone while it is still open in the editor: save_trade refuses it rather than seem to save it.
DELETED_MEANWHILE = "this trade has been deleted since it was opened here, so nothing was saved on it"


def format_duration(minutes: int | None) -> str:
    if minutes is None:
        return ""
    h, m = divmod(minutes, 60)
    if h and m:
        return f"{h}h {m}m"
    return f"{h}h" if h else f"{m}m"


def read_take_profits(stored) -> list[float]:
    """The trades.take_profits column as prices. Anything that isn't a JSON list of numbers reads as none."""
    try:
        prices = json.loads(stored) if stored else []
        if not isinstance(prices, list) or any(isinstance(p, bool) or not isinstance(p, (int, float)) for p in prices):
            return []
        prices = [float(p) for p in prices]
    except (TypeError, ValueError, OverflowError, RecursionError):
        return []
    return prices if all(math.isfinite(p) for p in prices) else []


def group_tags(tags: list[Tag]) -> dict[str, list[Tag]]:
    """Tags of one category grouped by their group name, in display order."""
    out: dict[str, list[Tag]] = {}
    for t in tags:
        out.setdefault(t.grp, []).append(t)
    return out


def _stamp(at: datetime | None) -> str | None:
    return at and at.strftime("%Y-%m-%d %H:%M:%S")


def _moment(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None


class Database:
    def __init__(self, path: Path = DB_PATH):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        SHOTS_DIR.mkdir(parents=True, exist_ok=True)
        self.path = Path(path)
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self._check_made_here()
        self._migrate()   # first: an older journal is brought up to the layout below before anything else changes
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        self._use_zone()
        self._seed_tags()
        self._seed_symbols()
        self._seed_accounts()
        self._daily_backup()

    def close(self):
        self.conn.close()

    def change_stamp(self) -> tuple[int, int]:
        """Changes when anything in the database changes: rows this app wrote (total_changes) plus anything another
        program committed (PRAGMA data_version). Views compare it to skip rebuilding when nothing changed."""
        return self.conn.total_changes, self.conn.execute("PRAGMA data_version").fetchone()[0]

    _writing = False

    @contextmanager
    def transaction(self):
        """Everything written inside is saved together, or none of it is. One inside another is part of it."""
        if self._writing:
            yield
            return
        self._writing = True
        try:
            with self.conn:
                yield
        finally:
            self._writing = False

    # ---- settings ---------------------------------------------------------

    def setting(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    def set_setting(self, key: str, value: str):
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))

    # Built-in tags / symbols (config.DEFAULT_TAGS / DEFAULT_SYMBOLS) are added back on every start if they're
    # missing. One you renamed is "missing" under its old name, so the old name is remembered here and skipped —
    # otherwise an empty copy of it would reappear next to your renamed one.
    _RENAMED_TAGS, _RENAMED_SYMBOLS = "renamed_default_tags", "renamed_default_symbols"

    def _renamed_defaults(self, key: str) -> list:
        saved = self.setting(key)
        try:
            return json.loads(saved) if saved else []
        except ValueError:
            return []

    def _note_renamed_default(self, key: str, item, renamed: bool):
        """renamed=True: don't add this built-in back. False: it's in use again under its own name."""
        items = [x for x in self._renamed_defaults(key) if x != item]
        if renamed:
            items.append(item)
        self.set_setting(key, json.dumps(items))

    # ---- the journal's time zone (home_zone.py) ------------------------------

    def _use_zone(self):
        zone = self.setting("time_zone")
        if zone is None:  # a new journal
            zone = home_zone.name()
            self.set_setting("time_zone", zone)
        home_zone.use(zone)

    def has_records(self) -> bool:
        return any(self.conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() for table in ("trades", "missed_reads"))

    def set_zone(self, zone: str):
        """Only while nothing is logged: every time that is saved means a moment in the zone it was logged in."""
        if zone not in home_zone.choices():
            raise ValueError(f"the time zone “{zone}” isn’t known on this PC")
        with self.transaction():
            self.conn.execute("DELETE FROM order_sightings")  # what screenshots saw so far, on the old zone's clock
            if self.has_records():
                raise ValueError("the time zone can’t be changed once something is logged")
            self.conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('time_zone', ?)", (zone,))
        home_zone.use(zone)

    def _check_zone(self):
        """Inside a save: the times being saved are on this window's clock, so it must still be the journal's. And it must
        still be this version's: an update may have changed what a trade is made of."""
        if self.conn.execute("PRAGMA user_version").fetchone()[0] > SCHEMA_VERSION:
            raise ValueError("a newer version of Afterbell Journal has been opened since. Close this window and open the app "
                             "again first")
        if self.setting("time_zone") != home_zone.name():
            raise ValueError("the journal’s time zone was changed in another window of the app. Close the app and open "
                             "it again first")

    # ---- accounts ---------------------------------------------------------

    def _seed_accounts(self):
        with self.conn:
            if not self.conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]:
                for i, (name, size) in enumerate(DEFAULT_ACCOUNTS):
                    self.conn.execute(
                        "INSERT INTO accounts (name, size, sort_order) VALUES (?, ?, ?)", (name, size, i))

    def accounts(self, active_only: bool = True) -> list[Account]:
        sql = "SELECT * FROM accounts" + (" WHERE active = 1" if active_only else "") + " ORDER BY sort_order, id"
        return [Account(r["id"], r["name"], r["size"], bool(r["active"])) for r in self.conn.execute(sql)]

    def accounts_by_id(self) -> dict[int, Account]:
        return {a.id: a for a in self.accounts(active_only=False)}

    def add_account(self, name: str, size: float) -> int:
        order = (self.conn.execute("SELECT MAX(sort_order) FROM accounts").fetchone()[0] or 0) + 1
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO accounts (name, size, sort_order) VALUES (?, ?, ?)", (name.strip(), size, order))
        return cur.lastrowid

    def update_account(self, account_id: int, name: str, size: float):
        with self.conn:
            self.conn.execute("UPDATE accounts SET name = ?, size = ? WHERE id = ?", (name.strip(), size, account_id))

    def set_account_active(self, account_id: int, active: bool):
        with self.conn:
            self.conn.execute("UPDATE accounts SET active = ? WHERE id = ?", (int(active), account_id))

    def account_usage(self) -> dict[int, int]:
        return {r[0]: r[1] for r in self.conn.execute(
            "SELECT account_id, COUNT(*) FROM trades WHERE is_open = 0 GROUP BY account_id")}

    def sticky_account_id(self) -> int:
        """The account new trades start on: the last one you picked."""
        active = self.accounts()
        saved = self.setting("last_account_id")
        if saved and any(a.id == int(saved) for a in active):
            return int(saved)
        return active[0].id if active else self.accounts(active_only=False)[0].id

    def set_sticky_account(self, account_id: int):
        self.set_setting("last_account_id", str(account_id))

    # ---- safety copies ----------------------------------------------------
    # Every save is committed to journal.db straight away. On top of that, the
    # first launch each day keeps a dated copy in backups/ (last BACKUPS_KEPT).

    def backup_to(self, target: Path):
        """Consistent copy of the live database (SQLite's own backup API)."""
        dest = sqlite3.connect(target)
        with dest:
            self.conn.backup(dest)
        dest.close()

    def _daily_backup(self):
        if not self.has_records():
            return
        try:
            BACKUP_DIR.mkdir(exist_ok=True)
            today = BACKUP_DIR / f"journal-{date.today().isoformat()}.db"
            if not today.exists():
                part = today.with_suffix(".part")
                part.unlink(missing_ok=True)
                self.backup_to(part)
                os.replace(part, today)   # a copy that was interrupted never counts as today's
            for old in sorted(BACKUP_DIR.glob("journal-*.db"))[:-BACKUPS_KEPT]:
                old.unlink(missing_ok=True)
            # Screenshots too: copy any not yet backed up (names are unique, so never overwritten).
            SHOT_BACKUP_DIR.mkdir(exist_ok=True)
            for shot in SHOTS_DIR.iterdir():
                if shot.is_file() and not (SHOT_BACKUP_DIR / shot.name).exists():
                    try:
                        shutil.copy2(shot, SHOT_BACKUP_DIR / "copying.part")
                        os.replace(SHOT_BACKUP_DIR / "copying.part", SHOT_BACKUP_DIR / shot.name)
                    except OSError:   # the others still count
                        log_error("making the daily safety copy of a screenshot")
        except (OSError, sqlite3.Error):   # never a reason not to open the journal; the next start tries again
            log_error("making the daily safety copy")

    # ---- migrations -------------------------------------------------------

    def _columns(self, table: str) -> set[str]:
        return {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}

    def _check_made_here(self):
        """Refuses a journal this version can't open, before anything in it is changed."""
        app_id, version = (self.conn.execute(f"PRAGMA {name}").fetchone()[0] for name in ("application_id", "user_version"))
        if not self.conn.execute("SELECT 1 FROM sqlite_master").fetchone():  # a new journal
            self.conn.execute(f"PRAGMA application_id = {APP_ID}")
            return
        if app_id != APP_ID:
            problem = "It was made by a different app, not by Afterbell Journal, so it can't be opened here."
        elif version > SCHEMA_VERSION:
            problem = "It was last used with a newer version of Afterbell Journal. Install the newest version to open it."
        else:
            return
        self.conn.close()
        raise RuntimeError(f"{problem}\n\nNothing in your journal was changed.")

    def _row_counts(self) -> dict[str, int]:
        names = [r[0] for r in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
        return {name: self.conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0] for name in names}

    def _checked_copy(self, target: Path, counts: dict[str, int]):
        """A copy of the journal as it is now, kept only once it has been opened again and is whole, with every row.
        Raises RuntimeError (nothing changed) when it can't be made."""
        part = target.with_name(target.name + ".part")
        try:
            part.unlink(missing_ok=True)
            self.backup_to(part)
            with closing(sqlite3.connect(part)) as copy:
                whole = copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                same = all(copy.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0] == n for name, n in counts.items())
            if not (whole and same):
                raise sqlite3.DatabaseError("the copy didn't come out the same as the journal")
            os.replace(part, target)
        except (OSError, sqlite3.Error) as e:
            with suppress(OSError):
                part.unlink(missing_ok=True)
            log_error("copying the journal before bringing it up to this version")
            self.conn.close()
            raise RuntimeError("Your journal needs a small change for this version of Afterbell Journal, and a safety copy is "
                               f"made first. That copy couldn't be made ({e}), so nothing in your journal was changed.\n\n"
                               "Make some room on your PC and open Afterbell Journal again.") from e

    def _migration_problem(self, before: dict[str, int], version: int) -> str:
        """What is wrong with the journal after its steps ran, or "" when nothing is."""
        whole = self.conn.execute("PRAGMA integrity_check").fetchone()[0]
        if whole != "ok":
            return f"the journal wasn't whole afterwards ({whole})"
        if self.conn.execute("PRAGMA foreign_key_check").fetchone():
            return "some rows pointed at rows that weren't there any more"
        dropped = {name for step in range(version + 1, SCHEMA_VERSION + 1) for name in MIGRATION_DROPS.get(step, ())}
        after = self._row_counts()
        for name, n in before.items():
            if name in dropped:
                continue
            if name not in after:
                return f"the {name} table was gone"
            if after[name] < n:
                return f"the {name} table had {after[name]} rows instead of {n}"
        return ""

    def _migrate(self):
        """Brings a journal from an older version up to SCHEMA_VERSION: all of it or, when anything goes wrong, none of it.
        A checked copy of it is kept first (journal.backup-v<version>.db), and after the steps the journal must be whole
        with every row still there, or they are all undone and the app doesn't open (update_launcher.py then goes back
        to the version before)."""
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if version == SCHEMA_VERSION:
            return
        if not version:   # a new journal: SCHEMA makes it in this layout
            self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            return
        before = self._row_counts()
        copy = self.path.with_name(f"journal.backup-v{version}.db")
        self._checked_copy(copy, before)
        self.conn.execute("PRAGMA foreign_keys = OFF")   # (does nothing inside a transaction: so before it)
        try:
            self.conn.execute("BEGIN IMMEDIATE")
            for step in range(version + 1, SCHEMA_VERSION + 1):
                for sql in MIGRATIONS[step]:
                    self.conn.execute(sql)
            if problem := self._migration_problem(before, version):
                raise sqlite3.DatabaseError(problem)
            self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            self.conn.commit()
        except (sqlite3.Error, KeyError) as e:
            with suppress(sqlite3.Error):
                self.conn.rollback()
            log_error(f"bringing the journal from layout {version} up to {SCHEMA_VERSION}")
            self.conn.close()
            raise RuntimeError("Your journal couldn't be brought up to this version of Afterbell Journal, so nothing in it was "
                               f"changed ({e}).\n\nA copy of it from before is kept in {copy}.") from e

    # ---- tags -------------------------------------------------------------

    def _seed_tags(self):
        # INSERT OR IGNORE means new entries in DEFAULT_TAGS show up on the next
        # start, while tags you archived in the app stay archived.
        renamed = {tuple(x) for x in self._renamed_defaults(self._RENAMED_TAGS)}
        with self.conn:
            for cat_index, (category, groups) in enumerate(DEFAULT_TAGS.items()):
                i = 0
                for grp, names in groups.items():
                    for name in names:
                        order = cat_index * 1000 + i
                        i += 1
                        if (category, name) in renamed:  # you renamed this one: don't bring the old name back
                            continue
                        self.conn.execute(
                            "INSERT OR IGNORE INTO tags (category, grp, name, sort_order) VALUES (?, ?, ?, ?)",
                            (category, grp, name, order),
                        )
                        self.conn.execute(
                            "UPDATE tags SET grp = ?, sort_order = ? WHERE category = ? AND name = ?",
                            (grp, order, category, name),
                        )

    def tags(self, active_only: bool = False) -> list[Tag]:
        sql = "SELECT * FROM tags"
        if active_only:
            sql += " WHERE active = 1"
        sql += " ORDER BY sort_order, id"
        return [Tag(r["id"], r["category"], r["name"], bool(r["active"]), r["grp"])
                for r in self.conn.execute(sql)]

    def tags_by_id(self) -> dict[int, Tag]:
        return {t.id: t for t in self.tags()}

    def categories(self, active_only: bool = False) -> dict[str, list[Tag]]:
        out: dict[str, list[Tag]] = {}
        for tag in self.tags(active_only):
            out.setdefault(tag.category, []).append(tag)
        return out

    def add_tag(self, category: str, name: str, grp: str = "") -> int:
        category, name, grp = category.strip(), name.strip(), grp.strip()
        rows = self.conn.execute("SELECT grp, sort_order FROM tags WHERE category = ?", (category,)).fetchall()
        if rows:
            in_group = [r[1] for r in rows if r[0] == grp]
            # new tags go at the end of their group (or the category), shifting later tags down
            order = (max(in_group) if in_group else max(r[1] for r in rows)) + 1
            with self.conn:
                self.conn.execute(
                    "UPDATE tags SET sort_order = sort_order + 1 WHERE category = ? AND sort_order >= ?",
                    (category, order),
                )
        else:  # new category goes after all existing ones
            overall = self.conn.execute("SELECT MAX(sort_order) FROM tags").fetchone()[0] or 0
            order = (overall // 1000 + 1) * 1000
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO tags (category, grp, name, sort_order) VALUES (?, ?, ?, ?)", (category, grp, name, order)
            )
        return cur.lastrowid

    def rename_tag(self, tag_id: int, name: str):
        name = name.strip()
        old = self.conn.execute("SELECT category, name FROM tags WHERE id = ?", (tag_id,)).fetchone()
        with self.conn:
            self.conn.execute("UPDATE tags SET name = ? WHERE id = ?", (name, tag_id))
        if old and old[1] != name:
            built_in = {(c, n) for c, groups in DEFAULT_TAGS.items() for names in groups.values() for n in names}
            if (old[0], old[1]) in built_in:
                self._note_renamed_default(self._RENAMED_TAGS, [old[0], old[1]], True)
            if (old[0], name) in built_in:  # renamed back to a built-in name
                self._note_renamed_default(self._RENAMED_TAGS, [old[0], name], False)

    def set_tag_active(self, tag_id: int, active: bool):
        with self.conn:
            self.conn.execute("UPDATE tags SET active = ? WHERE id = ?", (int(active), tag_id))

    def tag_usage(self) -> dict[int, int]:
        rows = self.conn.execute("SELECT tag_id, COUNT(*) FROM trade_tags "
                                 "WHERE trade_id IN (SELECT id FROM trades WHERE is_open = 0) GROUP BY tag_id")
        return {r[0]: r[1] for r in rows}

    # ---- trades -----------------------------------------------------------

    _FIELDS = ("account_id", "risk_amount",
               "trade_date", "trade_time", "exit_time", "exit_days", "needs_review", "symbol", "contract", "strategy",
               "strategy_other",
               "outcome", "amount", "exit_outcome", "exit_price", "pnl_override",
               "entry_price", "stop_price", "target_price", "contracts", "rr", "rr_manual", "quality",
               "reduced_risk", "rules_followed",
               "notes", "other_reason", "screenshot")

    def trades(self, where: str = "", params: tuple = (), open_too: bool = False) -> list[Trade]:
        """The trades, newest first. One that is still open has no result yet, so it is left out unless `open_too`: only
        the Journal's list and whatever looks for a trade that is there already ask for those."""
        rows = self.conn.execute(
            f"SELECT * FROM trades {where} ORDER BY trade_date DESC, trade_time DESC, id DESC", params
        ).fetchall()
        made, endings = (dict(self.conn.execute(sql)) for sql in (
            "SELECT trade_id, ROUND(SUM(pnl), 2) FROM trade_exit_fills GROUP BY trade_id",
            "SELECT trade_id, method FROM trade_evidence WHERE field = 'ending'"))
        offered: dict[int, set[str]] = {}
        for trade_id, name in self.conn.execute(
                "SELECT trade_id, field FROM trade_evidence WHERE state IN ('written', 'offered')"):
            offered.setdefault(trade_id, set()).add(name)
        tag_map: dict[int, set[int]] = {}
        for trade_id, tag_id in self.conn.execute("SELECT trade_id, tag_id FROM trade_tags"):
            tag_map.setdefault(trade_id, set()).add(tag_id)
        image_map: dict[int, list[TradeImage]] = {}
        for trade_id, filename, timeframe in self.conn.execute(
                "SELECT trade_id, filename, timeframe FROM trade_images ORDER BY trade_id, sort_order, id"):
            image_map.setdefault(trade_id, []).append(TradeImage(filename, timeframe))
        exit_map: dict[int, list[TradeExit]] = {}
        for r in self.conn.execute("SELECT * FROM trade_exits ORDER BY trade_id, sort_order, id"):
            exit_map.setdefault(r["trade_id"], []).append(
                TradeExit(r["kind"], r["price"], r["size"], r["pnl"], bool(r["pnl_typed"]), r["result"]))
        checklist_map: dict[int, dict[str, int]] = {}
        for trade_id, key, value in self.conn.execute("SELECT trade_id, key, value FROM trade_checklist"):
            checklist_map.setdefault(trade_id, {})[key] = value
        opened = dict(self.conn.execute("SELECT trade_id, side FROM trade_fills ORDER BY filled_at DESC, id DESC"))
        accounts = self.accounts_by_id()
        trades = []
        for r in rows:
            t = Trade(id=r["id"], tag_ids=tag_map.get(r["id"], set()), images=image_map.get(r["id"], []),
                      exits=exit_map.get(r["id"], []), checklist=checklist_map.get(r["id"], {}),
                      **{f: r[f] for f in self._FIELDS})
            t.rr_manual = bool(t.rr_manual)
            t.needs_review = bool(t.needs_review)
            t.pnl_override = bool(t.pnl_override)
            t.fills_pnl, t.filled_ending = made.get(t.id), endings.get(t.id, "")
            t.offered = frozenset(offered.get(t.id, ()))
            t.reduced_risk = bool(t.reduced_risk)
            t.rules_followed = None if t.rules_followed is None else bool(t.rules_followed)
            t.take_profits = read_take_profits(r["take_profits"])
            if r["breakeven"]:
                t.outcome = "breakeven"
            t.opened = opened.get(t.id, "")
            t.is_open = bool(r["is_open"])
            if t.is_open and not open_too:
                continue
            account = accounts.get(t.account_id)
            if account:
                t.account_name, t.account_size = account.name, account.size
            trades.append(t)
        return trades

    def set_needs_review(self, trade_id: int, flagged: bool):
        """The review flag saves on its own, the moment it's clicked."""
        with self.conn:
            self.conn.execute("UPDATE trades SET needs_review = ? WHERE id = ?", (int(flagged), trade_id))


    def trade(self, trade_id: int) -> Trade | None:
        found = self.trades("WHERE id = ?", (trade_id,), open_too=True)
        return found[0] if found else None

    def trades_in_month(self, year: int, month: int) -> list[Trade]:
        """The Journal's list: those still open are in it."""
        return self.trades("WHERE trade_date LIKE ?", (f"{year:04d}-{month:02d}-%",), open_too=True)

    def years(self, open_too: bool = False) -> set[int]:
        return {int(r[0]) for r in self.conn.execute("SELECT DISTINCT substr(trade_date, 1, 4) FROM trades"
                                                     + ("" if open_too else " WHERE is_open = 0"))}

    def month_counts(self, year: int) -> dict[int, int]:
        rows = self.conn.execute(
            "SELECT CAST(substr(trade_date, 6, 2) AS INTEGER), COUNT(*) FROM trades "
            "WHERE trade_date LIKE ? AND is_open = 0 GROUP BY 1",
            (f"{year:04d}-%",),
        )
        return {r[0]: r[1] for r in rows}


    # ---- strategies and questions (questions.py) ---------------------------

    def strategies(self, active_only: bool = True) -> list[Strategy]:
        sql = "SELECT * FROM strategies" + (" WHERE active = 1" if active_only else "") + " ORDER BY sort_order, id"
        return [Strategy(r["id"], r["name"], bool(r["active"])) for r in self.conn.execute(sql)]

    def add_strategy(self, name: str) -> int:
        order = (self.conn.execute("SELECT MAX(sort_order) FROM strategies").fetchone()[0] or 0) + 1
        with self.conn:
            return self.conn.execute("INSERT INTO strategies (name, sort_order) VALUES (?, ?)",
                                     (name.strip(), order)).lastrowid

    def rename_strategy(self, strategy_id: int, name: str):
        """Renames it on every trade and missed read too. Its checklist and the answers stay as they are."""
        name = name.strip()
        with self.conn:
            old = self.conn.execute("SELECT name FROM strategies WHERE id = ?", (strategy_id,)).fetchone()[0]
            self.conn.execute("UPDATE strategies SET name = ? WHERE id = ?", (name, strategy_id))
            self.conn.execute("UPDATE trades SET strategy = ? WHERE strategy = ?", (name, old))
            self.conn.execute("UPDATE missed_reads SET setup = ? WHERE setup = ?", (name, old))

    def set_strategy_active(self, strategy_id: int, active: bool):
        with self.conn:
            self.conn.execute("UPDATE strategies SET active = ? WHERE id = ?", (int(active), strategy_id))

    def strategy_usage(self) -> dict[str, int]:
        return {r[0]: r[1] for r in self.conn.execute(
            "SELECT strategy, COUNT(*) FROM trades WHERE is_open = 0 GROUP BY strategy")}

    def questions(self) -> list[Question]:
        """Every question, archived ones too: those asked on every trade first, then each strategy's checklist."""
        return [Question(r["text"], r["kind"], json.loads(r["options"]), r["strategy_id"], bool(r["active"]), r["id"])
                for r in self.conn.execute("SELECT q.* FROM questions q LEFT JOIN strategies s ON s.id = q.strategy_id "
                                           "ORDER BY s.sort_order, s.id, q.sort_order, q.id")]

    def save_question(self, q: Question) -> int:
        stored = (q.text.strip(), q.kind, json.dumps(q.options, ensure_ascii=False), int(q.active))
        with self.conn:
            if q.id is None:
                order = (self.conn.execute("SELECT MAX(sort_order) FROM questions").fetchone()[0] or 0) + 1
                q.id = self.conn.execute("INSERT INTO questions (text, kind, options, active, strategy_id, sort_order) "
                                         "VALUES (?, ?, ?, ?, ?, ?)", (*stored, q.strategy_id, order)).lastrowid
            else:
                self.conn.execute("UPDATE questions SET text = ?, kind = ?, options = ?, active = ? WHERE id = ?",
                                  (*stored, q.id))
        return q.id

    def order_questions(self, ids: list[int]):
        """Puts these questions, one checklist's, in the order given."""
        with self.conn:
            self.conn.executemany("UPDATE questions SET sort_order = ? WHERE id = ?",
                                  [(n, question_id) for n, question_id in enumerate(ids, start=1)])

    def answer_counts(self) -> dict[str, int]:
        """Question.key -> how many trades have an answer to it."""
        return dict(self.conn.execute("SELECT key, COUNT(*) FROM trade_checklist GROUP BY key"))

    # ---- symbols ----------------------------------------------------------

    def _seed_symbols(self):
        renamed = set(self._renamed_defaults(self._RENAMED_SYMBOLS))
        with self.conn:
            for i, name in enumerate(DEFAULT_SYMBOLS):
                if name not in renamed:  # a built-in symbol you renamed doesn't come back under its old name
                    self.conn.execute("INSERT OR IGNORE INTO symbols (name, sort_order) VALUES (?, ?)", (name, i))

    def symbols(self, active_only: bool = True) -> list[str]:
        sql = "SELECT name FROM symbols" + (" WHERE active = 1" if active_only else "") + " ORDER BY sort_order, id"
        return [r[0] for r in self.conn.execute(sql)]

    def symbol_rows(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM symbols ORDER BY sort_order, id").fetchall()

    def add_symbol(self, name: str):
        order = (self.conn.execute("SELECT MAX(sort_order) FROM symbols").fetchone()[0] or 0) + 1
        with self.conn:
            self.conn.execute("INSERT INTO symbols (name, sort_order) VALUES (?, ?)", (name.strip(), order))

    def rename_symbol(self, old: str, new: str):
        """Renames the quick-pick and every trade and missed read logged under the old name."""
        new = new.strip()
        with self.conn:
            self.conn.execute("UPDATE symbols SET name = ? WHERE name = ?", (new, old))
            self.conn.execute("UPDATE trades SET symbol = ? WHERE symbol = ?", (new, old))
            self.conn.execute("UPDATE missed_reads SET symbol = ? WHERE symbol = ?", (new, old))
        if old != new:
            if old in DEFAULT_SYMBOLS:
                self._note_renamed_default(self._RENAMED_SYMBOLS, old, True)
            if new in DEFAULT_SYMBOLS:  # renamed back to a built-in name
                self._note_renamed_default(self._RENAMED_SYMBOLS, new, False)

    def set_symbol_active(self, name: str, active: bool):
        with self.conn:
            self.conn.execute("UPDATE symbols SET active = ? WHERE name = ?", (int(active), name))

    def symbol_usage(self) -> dict[str, int]:
        return {r[0]: r[1] for r in self.conn.execute(
            "SELECT symbol, COUNT(*) FROM trades WHERE is_open = 0 GROUP BY symbol")}

    def traded_symbols(self) -> list[str]:
        """Quick-pick symbols first, then any other symbol that appears on a trade."""
        known = self.symbols(active_only=False)
        used = [r[0] for r in self.conn.execute(
            "SELECT DISTINCT symbol FROM trades WHERE symbol != '' AND is_open = 0 ORDER BY symbol")]
        return [s for s in known if s in used] + [s for s in used if s not in known]

    def save_trade(self, t: Trade) -> int:
        """Saves a trade as it is given. An open one stays open (close_trade closes it), and a closed one closed."""
        if t.is_open:  # no result yet, whatever is in those fields
            t.outcome, t.exit_outcome, t.pnl_override = "breakeven", "", False
            t.exits = [x for x in t.exits if x.kind == "partial"]   # what was taken so far
            t.exit_price, t.exit_time = None, ""
        if not t.exit_time or not t.exit_days or t.exit_days < 0:   # the days only mean something with an exit time
            t.exit_days = 0
        if t.account_id is None:  # every trade belongs to an account
            t.account_id = self.sticky_account_id()
        t.symbol = t.symbol.strip()
        t.contract = contracts.canonical(t.contract, int(t.trade_date[:4])) if t.contract.strip() else ""
        t.other_reason = t.other_reason.strip()
        t.strategy_other = t.strategy_other.strip() if t.strategy == OTHER_STRATEGY else ""
        # Breakeven is stored as its own flag (the outcome column only allows win/loss).
        if t.is_breakeven:
            t.amount = 0.0
        # Images: the first one is also kept in trades.screenshot (gallery thumbnail etc.).
        if not t.images and t.screenshot:
            t.images = [TradeImage(t.screenshot)]
        t.screenshot = t.images[0].filename if t.images else ""
        stored = {f: getattr(t, f) for f in self._FIELDS}
        stored["outcome"] = "win" if t.is_breakeven else t.outcome
        stored["breakeven"] = int(t.is_breakeven)
        stored["reduced_risk"] = int(t.reduced_risk)
        stored["rules_followed"] = None if t.rules_followed is None else int(t.rules_followed)
        if t.id is None:
            stored["is_open"] = int(t.is_open)
        fields = tuple(stored)
        values = tuple(stored.values())
        with self.transaction():
            if t.id is None:
                cur = self.conn.execute(
                    f"INSERT INTO trades ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})",
                    values,
                )
                t.id = cur.lastrowid
            else:
                saved = self.conn.execute(
                    f"UPDATE trades SET {', '.join(f + ' = ?' for f in fields)} WHERE id = ? AND is_open = ?",
                    values + (t.id, int(t.is_open)),
                ).rowcount
                if not saved:   # stop here: going on, a trade that is gone fails on its tags (an error nobody sees),
                    # or with none comes back as saved while nothing was
                    if self.trade(t.id) is None:
                        raise ValueError(DELETED_MEANWHILE)
                    raise ValueError(CLOSED_MEANWHILE if t.is_open else "this trade is still open")
                self.conn.execute("DELETE FROM trade_tags WHERE trade_id = ?", (t.id,))
                self.conn.execute("DELETE FROM trade_images WHERE trade_id = ?", (t.id,))
                self.conn.execute("DELETE FROM trade_exits WHERE trade_id = ?", (t.id,))
                self.conn.execute("DELETE FROM trade_checklist WHERE trade_id = ?", (t.id,))
            self.conn.executemany(
                "INSERT INTO trade_checklist (trade_id, key, value) VALUES (?, ?, ?)",
                [(t.id, key, int(value)) for key, value in t.checklist.items()],
            )
            self._add_ending(t)
            self.conn.executemany(
                "INSERT INTO trade_tags (trade_id, tag_id) VALUES (?, ?)", [(t.id, tid) for tid in t.tag_ids]
            )
            self.conn.executemany(
                "INSERT INTO trade_images (trade_id, filename, timeframe, sort_order) VALUES (?, ?, ?, ?)",
                [(t.id, im.filename, im.timeframe.strip(), i) for i, im in enumerate(t.images)],
            )
            self._check_zone()
        return t.id

    # ---- open trades ------------------------------------------------------------------------------

    def close_trade(self, t: Trade):
        """Saves an open trade as closed, with the result it has now. The only way one closes, whoever closes it: a
        screenshot or you. With transaction(), what belongs to it (its fills) is saved in the same step."""
        with self.transaction():
            if not self.conn.execute("UPDATE trades SET is_open = 0 WHERE id = ? AND is_open = 1", (t.id,)).rowcount:
                raise ValueError(CLOSED_MEANWHILE)
            self.save_trade(replace(t, is_open=False))

    def read_open(self) -> list[Trade]:
        """The trades that are open, and the closed ones that may not have had all their exits when they were saved:
        The fill review or an import wrote more on those than a risk, which can be worked out on any."""
        return self.trades("WHERE is_open = 1 OR id IN (SELECT trade_id FROM trade_evidence WHERE state = 'written' "
                           "AND field != 'risk_amount')", open_too=True)

    def written(self, trade_id: int) -> dict[str, float]:
        """What the fill review or an import put on a trade, not you: column -> value. Kept after the trade closes."""
        return {r[0]: r[1] for r in self.conn.execute(
            "SELECT field, value FROM trade_evidence WHERE trade_id = ? AND state = 'written'", (trade_id,))}

    def set_written(self, trade_id: int, values: dict[str, float]):
        with self.transaction():
            self.conn.execute("DELETE FROM trade_evidence WHERE trade_id = ? AND state = 'written'", (trade_id,))
            self.conn.executemany("INSERT OR REPLACE INTO trade_evidence (trade_id, field, value, state) "
                                  "VALUES (?, ?, ?, 'written')",
                                  [(trade_id, name, value) for name, value in values.items()])

    def set_offered(self, trade_id: int, names):
        """Remembers that a closed trade has been given these columns, or that you left them unticked: one that is
        blank later isn't filled in again by itself."""
        with self.transaction():   # (a trade deleted meanwhile has nothing to remember)
            self.conn.executemany("INSERT OR IGNORE INTO trade_evidence (trade_id, field, state) "
                                  "SELECT ?, ?, 'offered' WHERE EXISTS (SELECT 1 FROM trades WHERE id = ?)",
                                  [(trade_id, name, trade_id) for name in names])

    # ---- filling in what's missing on a trade already in the journal (import of an Orders file) ----

    _FILLABLE = frozenset({"stop_price", "target_price", "risk_amount", "rr"})
    # What a fill-in was planned from. If any of it changed since the preview was built, nothing is written.
    _GUARDED = ("stop_price", "target_price", "risk_amount", "rr", "rr_manual", "entry_price", "contracts",
                "exit_outcome", "pnl_override")

    def fill_guard(self, trade_id: int) -> dict:
        """The values a fill-in depends on, as they are now: the guarded columns, and
        "exits", the number of the trade's partial exits. {} when the trade is gone."""
        row = self.conn.execute(
            f"SELECT {', '.join(self._GUARDED)}, (SELECT COUNT(*) FROM trade_exits WHERE trade_id = trades.id) AS exits "
            "FROM trades WHERE id = ?", (trade_id,)).fetchone()
        return dict(row) if row else {}

    def fill_blanks(self, trade_id: int, sets: dict, seen: dict) -> bool:
        """Writes `sets` (stop, take profit, risk, R:R only) onto a trade, but only if it is still exactly as
        fill_guard saw it (`seen`). True = the trade was unchanged, so `sets` is now on it; False = it changed
        meanwhile and nothing was written. One statement on the trade's own row: tags, screenshots, exits and the
        checklist are never read or rewritten."""
        refused = sorted(set(sets) - self._FILLABLE)
        if refused:
            raise ValueError(f"fill_blanks never writes {', '.join(refused)}")
        if "exits" not in seen or any(col not in seen for col in self._GUARDED):
            return False
        where = (f"id = ? AND {' AND '.join(col + ' IS ?' for col in self._GUARDED)} "
                 "AND (SELECT COUNT(*) FROM trade_exits WHERE trade_id = trades.id) = ?")
        params = (trade_id, *(seen[col] for col in self._GUARDED), seen["exits"])
        if not sets:
            return self.conn.execute(f"SELECT 1 FROM trades WHERE {where}", params).fetchone() is not None
        with self.conn:
            cur = self.conn.execute(
                f"UPDATE trades SET {', '.join(col + ' = ?' for col in sets)} WHERE {where}",
                (*sets.values(), *params))
        return cur.rowcount == 1

    def _add_ending(self, t: Trade):
        self.conn.execute("DELETE FROM trade_evidence WHERE trade_id = ? AND field = 'ending'", (t.id,))
        if t.filled_ending:
            self.conn.execute("INSERT INTO trade_evidence (trade_id, field, method) VALUES (?, 'ending', ?)",
                              (t.id, t.filled_ending))
        self.conn.executemany(
            "INSERT INTO trade_exits (trade_id, kind, price, size, pnl, pnl_typed, result, sort_order) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(t.id, x.kind, x.price, x.size, x.pnl, int(x.pnl_typed), x.result, i) for i, x in enumerate(t.exits)])

    def fill_ending(self, t: Trade):
        """Writes how a closed trade ended (closing.told_better): its partials or its Outcome, and nothing else of it.
        Only right after fill_blanks found the trade unchanged."""
        with self.transaction():
            self.conn.execute("UPDATE trades SET exit_outcome = ?, pnl_override = ? WHERE id = ?",
                              (t.exit_outcome, int(t.pnl_override), t.id))
            self.conn.execute("DELETE FROM trade_exits WHERE trade_id = ?", (t.id,))
            self._add_ending(t)

    # ---- timeframe labels (for screenshots) ----------------------------------

    def timeframes(self) -> list[str]:
        saved = self.setting("timeframes")
        return json.loads(saved) if saved else list(DEFAULT_TIMEFRAMES)

    def set_timeframes(self, labels: list[str]):
        clean = []
        for label in labels:
            label = label.strip()
            if label and label not in clean:
                clean.append(label)
        self.set_setting("timeframes", json.dumps(clean))

    def delete_trade(self, trade_id: int):
        trade = self.trade(trade_id)
        with self.conn:
            self.conn.execute("DELETE FROM trades WHERE id = ?", (trade_id,))
        if trade:
            for name in {im.filename for im in trade.images} | ({trade.screenshot} if trade.screenshot else set()):
                self.remove_screenshot(name)

    # ---- fills read from TradingView ----------------------------------------

    def stored_fill_keys(self) -> dict[str, int]:
        """fill_key -> the trade it was applied to, for every fill read so far."""
        return {r[0]: r[1] for r in self.conn.execute("SELECT fill_key, trade_id FROM trade_fills")}

    def trade_fills(self, trade_id: int) -> list[sqlite3.Row]:
        """The fills added to one trade, oldest first."""
        return self.conn.execute(
            "SELECT * FROM trade_fills WHERE trade_id = ? ORDER BY filled_at, id", (trade_id,)).fetchall()

    def add_trade_fills(self, trade_id: int, fills) -> None:
        """Links fills (fill_review.Fill) to a trade. A fill already linked to a trade stays with that trade: it is never
        moved."""
        rows = [(trade_id, f.key, f.symbol, f.side, f.qty, f.price, f.at.strftime("%Y-%m-%d %H:%M:%S"), f.order_id)
                for f in fills]
        with self.transaction():
            self.conn.executemany(
                "INSERT INTO trade_fills (trade_id, fill_key, symbol, side, qty, price, filled_at, order_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (fill_key) DO NOTHING", rows)
        self._contract_from_fills(trade_id)

    # ---- order tracking (tracking.py) ---------------------------------------------------------------

    def add_sightings(self, sightings) -> int:
        """Remembers the orders of a screenshot. Only one that is new, or has changed since it was last seen, adds a row.
        Returns how many did."""
        same = "account = ? AND contract = ? AND order_id = ? AND side = ? AND type = ? AND kind = ?"
        values = "status = ? AND price IS ? AND qty IS ? AND filled IS ? AND updated_at IS ? AND position = ?"
        added = 0
        with self.conn:
            for s in sightings:
                order = (s.account, s.contract, s.order_id, s.side, s.type_text, s.kind)
                what = (s.status, s.price, s.qty, s.filled, _stamp(s.at), s.position)
                # Orders with no number can't be told apart, so one of those is only new when none was ever like it.
                last = f" AND id = (SELECT MAX(id) FROM order_sightings WHERE {same})" if s.order_id else ""
                if self.conn.execute(f"SELECT 1 FROM order_sightings WHERE {same} AND {values}{last} LIMIT 1",
                                     order + what + (order if last else ())).fetchone():
                    continue
                self.conn.execute(
                    "INSERT INTO order_sightings (account, contract, order_id, side, type, kind, status, price, qty, "
                    "filled, updated_at, position, seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (*order, *what, _stamp(s.seen_at)))
                added += 1
        return added

    def sightings(self, position: str) -> list[tracking.Sighting]:
        """What screenshots have seen of an open position's orders, oldest first."""
        return self._sightings("position = ? ORDER BY seen_at, id", position)

    def looks(self) -> list[tracking.Sighting]:
        """The positions screenshots saw open, the latest first."""
        return self._sightings("kind = ? ORDER BY seen_at DESC, id DESC", tracking.LOOK)

    def _sightings(self, where: str, value: str) -> list[tracking.Sighting]:
        return [tracking.Sighting(r["account"], r["contract"], r["order_id"], _moment(r["seen_at"]), r["side"],
                                  r["type"], r["kind"], r["status"], r["price"], r["qty"], r["filled"],
                                  _moment(r["updated_at"]), r["position"])
                for r in self.conn.execute(f"SELECT * FROM order_sightings WHERE {where}", (value,))]

    def save_track(self, trade_id: int, track: tracking.Track):
        """Keeps what the orders and fills showed of a trade. What was known before is never lost to a table or file
        that shows less (tracking.keep_best)."""
        track = tracking.keep_best(self.track(trade_id),
                                   tracking.under_stored_keys(track, self.trade_fills(trade_id)))
        orders = [(trade_id, role, n, o.price, o.qty, getattr(o, "filled", None), o.order_id)
                  for role, found in (("initial_stop", track.initial), ("final_stop", track.final),
                                      ("target", track.targets)) for n, o in enumerate(found)]
        moved = None if track.moved is None else int(track.moved)
        with self.transaction():
            for table in ("trade_orders", "trade_exit_fills", "trade_evidence"):
                kept = (" AND state NOT IN ('written', 'offered') AND field != 'ending'" if table == "trade_evidence"
                        else "")
                self.conn.execute(f"DELETE FROM {table} WHERE trade_id = ?{kept}", (trade_id,))
            self.conn.executemany("INSERT INTO trade_orders (trade_id, role, sort_order, price, qty, filled, order_id) "
                                  "VALUES (?, ?, ?, ?, ?, ?, ?)", orders)
            self.conn.executemany("INSERT INTO trade_exit_fills (trade_id, fill_key, price, qty, filled_at, pnl, r) "
                                  "VALUES (?, ?, ?, ?, ?, ?, ?)",
                                  [(trade_id, x.key, x.price, x.qty, _stamp(x.at), x.pnl, x.r) for x in track.exits])
            self.conn.executemany("INSERT INTO trade_evidence (trade_id, field, value, method, state, since, at) "
                                  "VALUES (?, ?, ?, ?, ?, ?, ?)", [
                *((trade_id, f"later stop {n}", price, "", "", None, None) for n, price in enumerate(track.later)),
                (trade_id, "stop", track.stop, track.method, track.state, None, None),
                (trade_id, "stop_moved", moved, "", "", _stamp(track.moved_from), _stamp(track.moved_at)),
                (trade_id, "risk", track.risk, track.size, "", None, None),
                *((trade_id, f"exit {x.key}", None, x.how, "", None, None) for x in track.exits if x.how),
                *((trade_id, f"target {n}", None, "dropped" if t.dropped else "not known", "", None, None)
                  for n, t in enumerate(track.targets) if t.dropped is not False)])

    def track(self, trade_id: int) -> tracking.Track | None:
        """What is known of a trade's stops, targets and exits; None when nothing was ever recorded."""
        said = {r["field"]: r for r in
                self.conn.execute("SELECT * FROM trade_evidence WHERE trade_id = ? "
                                  "AND state NOT IN ('written', 'offered')", (trade_id,))}
        if "stop" not in said:
            return None
        orders = self.conn.execute("SELECT * FROM trade_orders WHERE trade_id = ? ORDER BY role, sort_order",
                                   (trade_id,)).fetchall()
        exits = self.conn.execute(
            "SELECT x.*, COALESCE(f.order_id, '') AS order_id FROM trade_exit_fills x LEFT JOIN trade_fills f "
            "ON f.fill_key = x.fill_key WHERE x.trade_id = ? ORDER BY x.filled_at, x.rowid", (trade_id,)).fetchall()

        def dropped(n: int) -> bool | None:
            return said[f"target {n}"]["method"] == "dropped" or None if f"target {n}" in said else False

        def legs(role: str) -> tuple[tracking.Leg, ...]:
            return tuple(tracking.Leg(r["price"], r["qty"], r["order_id"]) for r in orders if r["role"] == role)

        stop, moved = said["stop"], said["stop_moved"]
        return tracking.Track(
            initial=legs("initial_stop"), stop=stop["value"], state=stop["state"], method=stop["method"],
            final=legs("final_stop"),
            later=tuple(r["value"] for name, r in said.items() if name.startswith("later stop")),
            moved=None if moved["value"] is None else bool(moved["value"]),
            moved_from=_moment(moved["since"]), moved_at=_moment(moved["at"]), risk=said["risk"]["value"],
            size=said["risk"]["method"],
            targets=tuple(tracking.Target(r["price"], r["qty"], r["filled"], r["order_id"],
                                          dropped(r["sort_order"])) for r in orders if r["role"] == "target"),
            exits=tuple(tracking.Exit(r["fill_key"], r["price"], r["qty"], _moment(r["filled_at"]), r["pnl"], r["r"],
                                      order_id=r["order_id"], how=said[name]["method"] if (
                                          name := f"exit {r['fill_key']}") in said else "") for r in exits))

    # ---- prices read from a screenshot (recovery.py) ------------------------------------------------

    def readings(self, trade_id: int) -> list[recovery.Suggestion]:
        """Every price that was suggested for a trade, answered or not, oldest first."""
        return [recovery.Suggestion(r["field"], r["price"], r["qty"], r["method"], r["answer"],
                                    tuple(filter(None, r["pictures"].split("/")))) for r in
                self.conn.execute("SELECT * FROM trade_readings WHERE trade_id = ? ORDER BY rowid", (trade_id,))]

    def save_readings(self, trade_id: int, readings):
        """Keeps a trade's suggestions and your answers to them: all it has now, so one that isn't listed is gone."""
        with self.transaction():
            self.conn.execute("DELETE FROM trade_readings WHERE trade_id = ?", (trade_id,))
            self.conn.executemany(
                "INSERT INTO trade_readings (trade_id, field, price, method, qty, answer, pictures) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(trade_id, *s.key, s.qty, s.answer, "/".join(s.pictures)) for s in readings])

    def picture_was_read(self, filename: str, method: str = recovery.SCREENSHOT) -> bool:
        return self.conn.execute("SELECT 1 FROM picture_readings WHERE filename = ? AND method = ?",
                                 (filename, method)).fetchone() is not None

    def set_picture_read(self, filename: str, method: str = recovery.SCREENSHOT):
        with self.transaction():
            self.conn.execute("INSERT OR IGNORE INTO picture_readings (filename, method) VALUES (?, ?)",
                              (filename, method))

    # ---- the exact futures contract (contracts.py) ------------------------------------------------

    def set_take_profits(self, trade_id: int, prices):
        """Records every take-profit order found for a trade (nearest first)."""
        prices = [float(p) for p in prices]
        with self.transaction():
            self.conn.execute("UPDATE trades SET take_profits = ? WHERE id = ?",
                              (json.dumps(prices) if prices else "", trade_id))

    def _write_contract(self, trade_id: int, contract: str):
        self.conn.execute("UPDATE trades SET contract = ? WHERE id = ?", (contract, trade_id))

    def _contract_from_fills(self, trade_id: int):
        """After fills are added to a trade: their contract replaces a blank one or one that was only worked out
        from the date. A contract typed by hand (anything else) is left alone."""
        row = self.conn.execute(
            "SELECT symbol, trade_date, trade_time, contract FROM trades WHERE id = ?", (trade_id,)).fetchone()
        if not row:
            return
        found = contracts.from_fills(self.trade_fills(trade_id), int(row["trade_date"][:4]))
        guess = contracts.from_date(row["symbol"], row["trade_date"], row["trade_time"])
        if found and found != row["contract"] and row["contract"] in ("", guess):
            with self.transaction():
                self._write_contract(trade_id, found)

    def ensure_contract(self, t: Trade) -> str:
        """The trade's contract, working it out (fills, then date) and saving it the first time it's needed.
        '' when it can't be worked out."""
        if t.contract or t.id is None:
            return t.contract
        found, _ = contracts.resolve(t.symbol, t.trade_date, t.trade_time, self.trade_fills(t.id))
        if found:
            with self.conn:
                self._write_contract(t.id, found)
            t.contract = found
        return found

    # ---- missed reads (never part of trades or trade stats) ---------------------

    _MISSED_FIELDS = ("read_date", "read_time", "symbol", "direction", "setup", "entry_price", "stop_price",
                      "target_price", "partial_tp", "partial_pct", "outcome", "notes")

    def missed_reads(self, where: str = "", params: tuple = ()) -> list[MissedRead]:
        rows = self.conn.execute(
            f"SELECT * FROM missed_reads {where} ORDER BY read_date DESC, read_time DESC, id DESC", params).fetchall()
        images: dict[int, list[str]] = {}
        for read_id, filename in self.conn.execute(
                "SELECT read_id, filename FROM missed_read_images ORDER BY read_id, sort_order, id"):
            images.setdefault(read_id, []).append(filename)
        return [MissedRead(id=r["id"], images=images.get(r["id"], []), **{f: r[f] for f in self._MISSED_FIELDS})
                for r in rows]

    def missed_read(self, read_id: int) -> MissedRead | None:
        found = self.missed_reads("WHERE id = ?", (read_id,))
        return found[0] if found else None

    def save_missed_read(self, m: MissedRead) -> int:
        m.symbol, m.notes = m.symbol.strip(), m.notes.strip()
        stored = {f: getattr(m, f) for f in self._MISSED_FIELDS}
        with self.conn:
            if m.id is None:
                cur = self.conn.execute(
                    f"INSERT INTO missed_reads ({', '.join(stored)}) VALUES ({', '.join('?' * len(stored))})",
                    tuple(stored.values()))
                m.id = cur.lastrowid
            else:
                self.conn.execute(f"UPDATE missed_reads SET {', '.join(f + ' = ?' for f in stored)} WHERE id = ?",
                                  tuple(stored.values()) + (m.id,))
                self.conn.execute("DELETE FROM missed_read_images WHERE read_id = ?", (m.id,))
            self.conn.executemany("INSERT INTO missed_read_images (read_id, filename, sort_order) VALUES (?, ?, ?)",
                                  [(m.id, name, i) for i, name in enumerate(m.images)])
            self._check_zone()
        return m.id

    def delete_missed_read(self, read_id: int):
        m = self.missed_read(read_id)
        with self.conn:
            self.conn.execute("DELETE FROM missed_reads WHERE id = ?", (read_id,))
        for name in (m.images if m else []):
            self.remove_screenshot(name)

    # ---- screenshots ------------------------------------------------------

    @staticmethod
    def new_screenshot_name(ext: str = ".png") -> str:
        return f"{uuid.uuid4().hex}{ext}"

    def import_screenshot(self, src: str) -> str:
        name = self.new_screenshot_name(Path(src).suffix.lower() or ".png")
        shutil.copy2(src, SHOTS_DIR / name)
        return name

    @staticmethod
    def remove_screenshot(name: str):
        """Replaced / deleted screenshots go to backups/screenshots instead of being erased. Only a plain file name in
        the screenshots folder: a name with a folder or drive in it (from a doctored backup, say) is left alone, so
        deleting a trade can never move a file from anywhere else."""
        if not plain_file_name(name):
            log("a screenshot whose name isn't a plain file name was left where it is")   # (not named)
            return
        src = SHOTS_DIR / name
        if not src.exists():
            return
        try:
            SHOT_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
            os.replace(src, SHOT_BACKUP_DIR / name)
        except OSError:
            log_error("setting a removed screenshot aside")

    # ---- export -----------------------------------------------------------

    def export_csv(self, path: str):
        tags = self.tags_by_id()
        categories = list(self.categories())
        questions = self.questions()
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["account", "account size", "risk", "risk %",
                        "date", "entry time", "exit time", "duration", "session", "needs review", "symbol",
                        "strategy", "result", "amount", "pnl", "outcome", "exit price", "pnl overridden", "r multiple",
                        "entry", "stop loss", "take profit", "rr", "quality",
                        *categories, "other", "notes", "screenshot", "all screenshots",
                        "reduced risk", "rules followed", "exits", "answers", "contracts"])
            for t in reversed(self.trades()):
                per_cat = {c: [] for c in categories}
                for tid in t.tag_ids:
                    if tid in tags:
                        per_cat[tags[tid].category].append(tags[tid].name)
                w.writerow([f"'{v}" if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r") else v for v in [
                    t.account_name, t.account_size, t.risk_amount,
                    round(t.risk_pct, 3) if t.risk_pct is not None else None,
                    t.trade_date, fmt_time(t.trade_time), fmt_time(t.exit_time), t.duration_label,
                    " / ".join(t.sessions),
                    "yes" if t.needs_review else "", t.symbol, t.strategy_label, t.outcome,
                    t.amount, t.pnl, EXIT_OUTCOMES.get(t.exit_outcome, ""), t.exit_price,
                    "yes" if t.pnl_typed else "", round(t.r_multiple, 2) if t.r_multiple is not None else None,
                    t.entry_price, t.stop_price, t.target_price,
                    round(t.rr, 2) if t.rr is not None else None, t.quality or None,
                    *("; ".join(sorted(per_cat[c])) for c in categories),
                    t.other_reason, t.notes, t.screenshot_path,
                    "; ".join(f"{im.timeframe or 'untitled'}: {SHOTS_DIR / im.filename}" for im in t.images),
                    "yes" if t.reduced_risk else "no",
                    "" if t.rules_followed is None else "yes" if t.rules_followed else "no",
                    "; ".join(f"{x.kind}{' ' + EXIT_OUTCOMES.get(x.result, '') if x.result else ''}: "
                              f"{x.size if x.size is not None else '?'} @ {x.price if x.price is not None else '?'} "
                              f"= {x.pnl:.2f}" for x in t.exits),
                    "; ".join(answered_lines(questions, t.checklist)),
                    t.contracts,
                ]])   # text a spreadsheet would run as a formula gets a ' in front, as on the phone
