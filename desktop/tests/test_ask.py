"""The Assistant (ask.py): questions in everyday words, answered from the trades alone. No AI and no network.

Run with the others (tools/run_tests.py), or on its own:
    python -I -B -X utf8 -m unittest discover -s tests -p "test_ask.py" -v

Every trade here is made up. Today is Wednesday 9 December 2026. MGC is gold and MNQ the Nasdaq.
"""
from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for _p in (str(TESTS), str(TESTS.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import home_zone  # noqa: E402

home_zone.use("America/New_York")

import ask  # noqa: E402
from db import Account, Tag, Trade  # noqa: E402

TODAY = date(2026, 12, 9)
REVENGE = Tag(1, "Mistakes", "Revenge trade")
FOMO = Tag(2, "Mistakes", "FOMO entry")
NEWS = Tag(3, "Setups", "News")
_next = iter(range(1, 1000))


def trade(day: str, sym: str, pnl: float, time: str = "10:00", side: str = "long", risk: float | None = 100,
          rules: bool | None = True, tags=(), strategy: str = "Breakout", account: int = 1, exit_time: str = "",
          is_open: bool = False, exit_outcome: str = "", **more) -> Trade:
    entry = 4000.0
    stop = entry - 10 if side == "long" else entry + 10
    outcome = "win" if pnl > 0 else "loss" if pnl < 0 else "breakeven"
    return Trade(id=next(_next), trade_date=day, trade_time=time, exit_time=exit_time, symbol=sym, outcome=outcome,
                 amount=abs(pnl), risk_amount=risk, entry_price=entry, stop_price=stop, rules_followed=rules,
                 tag_ids=set(tags), strategy=strategy, account_id=account, account_name={1: "Main", 2: "Eval"}[account],
                 is_open=is_open, exit_outcome=exit_outcome, **more)


TRADES = [
    trade("2026-11-02", "MGC", 250, "09:15", exit_outcome="tp"),                         # Mon
    trade("2026-11-06", "MNQ", -120, "14:30", side="short", rules=False, tags={REVENGE.id}),   # Fri
    trade("2026-11-06", "MNQ", -80, "15:10", side="short", exit_outcome="sl"),          # Fri
    trade("2026-11-13", "MGC", -200, "10:05", tags={FOMO.id}, rules=False, exit_outcome="sl"),  # Fri
    trade("2026-11-20", "MGC", 300, "11:00", strategy="Pullback"),                       # Fri
    trade("2026-12-01", "MNQ", -318.5, "09:45", exit_time="10:30", account=2),           # Tue
    trade("2026-12-03", "MGC", -412, "13:20", side="short", exit_time="13:50", rules=False, exit_outcome="sl"),  # Thu
    trade("2026-12-03", "MGC", 150, "16:00", exit_time="18:10", tags={NEWS.id}),        # Thu
    trade("2026-12-04", "MNQ", 0, "10:10", strategy="Pullback"),                         # Fri, break-even
    trade("2026-12-07", "MGC", -100, "08:30", exit_outcome="sl"),                        # Mon
    trade("2026-12-08", "MGC", 500, "09:00", strategy="Pullback", exit_outcome="tp"),     # Tue
    trade("2026-12-09", "MNQ", 0, "09:30", is_open=True),                                # open now
]
J = ask.Journal(TRADES, {t.id: t for t in (REVENGE, FOMO, NEWS)}, [Account(1, "Main", 50000), Account(2, "Eval", 0)],
                ["Breakout", "Pullback"], TODAY)
BY_ID = {t.id: t for t in TRADES}


def ask_(question: str, journal: ask.Journal = J) -> ask.Answer:
    return ask.answer(question, journal)


def pnls(a: ask.Answer) -> list[float]:
    return [r.pnl for r in a.trades]


class TradeLists(unittest.TestCase):
    def test_biggest_losing_trades_this_month(self):
        a = ask_("what were my biggest losing trades this month?")
        self.assertTrue(a.understood)
        self.assertEqual(pnls(a), [-412, -318.5, -100])
        self.assertIn("December 2026", a.read_as)
        self.assertIn("losses", a.read_as)
        self.assertEqual(a.trades[0].label, "3 Dec · MGC · Short")
        self.assertEqual(a.trades[0].r, -4.12)

    def test_every_row_is_a_real_trade_to_open(self):
        for q in ("biggest losses", "last 5 trades", "longest losing streak", "how much did I make on gold"):
            for row in ask_(q).trades:
                self.assertIn(row.id, BY_ID, q)

    def test_best_trades_are_the_biggest_wins_first(self):
        self.assertEqual(pnls(ask_("best trades")), [500, 300, 250, 150])

    def test_top_three_and_a_number_in_words(self):
        self.assertEqual(pnls(ask_("top 3 winning trades")), [500, 300, 250])
        self.assertEqual(pnls(ask_("my two biggest losses")), [-412, -318.5])

    def test_worst_trades_in_r(self):
        a = ask_("worst trades in R")
        self.assertEqual([r.r for r in a.trades][:2], [-4.12, -3.185])

    def test_last_trades_newest_first_and_open_ones_left_out(self):
        a = ask_("my last 3 trades")
        self.assertEqual([r.id for r in a.trades], [TRADES[10].id, TRADES[9].id, TRADES[8].id])

    def test_open_trades_only_when_asked(self):
        a = ask_("show my open trades")
        self.assertEqual([r.id for r in a.trades], [TRADES[11].id])

    def test_filters_combine(self):
        a = ask_("show my shorts on MNQ in November")
        self.assertEqual(sorted(pnls(a)), [-120, -80])
        self.assertIn("short", a.read_as)
        self.assertIn("November 2026", a.read_as)

    def test_a_tag_by_name(self):
        a = ask_("show me my revenge trades")
        self.assertEqual(pnls(a), [-120])

    def test_mistakes_and_rules(self):
        self.assertEqual(sorted(pnls(ask_("trades with mistakes"))), [-200, -120])
        self.assertEqual(sorted(pnls(ask_("trades where I broke my rules"))), [-412, -200, -120])

    def test_time_of_day(self):
        self.assertEqual(sorted(pnls(ask_("trades after 2pm"))), [-120, -80, 150])
        self.assertEqual(sorted(pnls(ask_("trades in the morning"))), [-318.5, -200, -100, 0, 250, 300, 500])
        self.assertEqual(sorted(pnls(ask_("trades between 9am and 10am"))), [-318.5, 250, 500])

    def test_dates(self):
        self.assertEqual(sorted(pnls(ask_("trades on 3 dec"))), [-412, 150])
        self.assertEqual(sorted(pnls(ask_("trades since december 4"))), [-100, 0, 500])
        self.assertEqual(sorted(pnls(ask_("trades from 1 dec to 3 dec"))), [-412, -318.5, 150])
        self.assertEqual(sorted(pnls(ask_("trades last week"))), [-412, -318.5, 0, 150])
        self.assertEqual(sorted(pnls(ask_("trades yesterday"))), [500])

    def test_how_it_ended(self):
        self.assertEqual(sorted(pnls(ask_("trades where I got stopped out"))), [-412, -200, -100, -80])
        self.assertEqual(sorted(pnls(ask_("trades that hit my target"))), [250, 500])

    def test_an_account_and_a_strategy(self):
        self.assertEqual(pnls(ask_("trades on the eval account")), [-318.5])
        self.assertEqual(sorted(pnls(ask_("pullback trades"))), [0, 300, 500])


class Figures(unittest.TestCase):
    def test_how_much_lost_breaking_rules(self):
        a = ask_("How much have I lost when I broke my rules?")
        self.assertIn("−$732.00", a.text)
        self.assertIn("rules broken", a.read_as)

    def test_net_on_gold(self):
        a = ask_("how much did I make on gold")
        self.assertIn("+$488.00", a.text)       # 250 - 200 + 300 - 412 + 150 - 100 + 500
        self.assertIn("gold (MGC)", a.read_as)

    def test_win_rate_leaves_break_even_out(self):
        a = ask_("what's my win rate")
        self.assertIn("40%", a.text)            # 4 wins of 10 decided (one break-even, one open)

    def test_count_on_a_day(self):
        self.assertIn("2 trades", ask_("how many trades did I take on 3 dec").text)

    def test_average_r_on_fridays(self):
        a = ask_("average R on fridays")
        self.assertIn("Fridays", a.read_as)
        self.assertIn("−0.20R", a.text)          # (-1.2 - 0.8 - 2 + 3 + 0) / 5

    def test_how_long_trades_last(self):
        a = ask_("how long do I hold my trades")
        self.assertIn("1 h 8 min", a.text)        # 45, 30 and 130 minutes


class Splits(unittest.TestCase):
    def test_win_rate_by_symbol(self):
        a = ask_("win rate by symbol")
        self.assertEqual({g.label: g.value for g in a.groups}, {"MGC": "57%", "MNQ": "0%"})

    def test_worst_day(self):
        a = ask_("worst day")
        self.assertIn("1 Dec 2026", a.text)
        self.assertIn("−$318.50", a.text)
        self.assertEqual([g.label for g in a.groups][:2], ["1 Dec 2026", "3 Dec 2026"])

    def test_best_day_of_the_week(self):
        a = ask_("best day of the week")
        self.assertTrue(a.text.startswith("Your best weekday"), a.text)
        self.assertIn("Tuesday", a.text)          # -318.5 + 500

    def test_which_strategy_makes_the_most_money(self):
        a = ask_("which strategy makes the most money?")
        self.assertIn("Pullback", a.text)
        self.assertIn("+$800.00", a.text)

    def test_best_time_of_day(self):
        a = ask_("best time of day")
        self.assertIn("9 am", a.text.replace("9:00 am", "9 am"))

    def test_a_row_keeps_its_trades(self):
        a = ask_("p/l by weekday")
        friday = next(g for g in a.groups if g.label == "Friday")
        self.assertEqual(len(friday.ids), 5)          # the break-even one too
        self.assertTrue(set(friday.ids) <= set(BY_ID))


class Comparisons(unittest.TestCase):
    def test_gold_vs_nasdaq(self):
        a = ask_("win rate on gold vs nasdaq")
        self.assertEqual([g.value for g in a.groups], ["57%", "0%"])
        self.assertIn("Gold (MGC) has the higher win rate", a.text)

    def test_longs_vs_shorts(self):
        a = ask_("longs vs shorts")
        self.assertEqual([g.label for g in a.groups], ["Long", "Short"])

    def test_fridays_or_mondays(self):
        a = ask_("am I better on fridays or mondays")
        self.assertEqual([g.label for g in a.groups], ["Fridays", "Mondays"])
        self.assertIn("Fridays", a.text)

    def test_rules_followed_vs_broken(self):
        a = ask_("rules followed vs rules broken")
        self.assertEqual([g.net for g in a.groups], [701.5, -732])


class Streaks(unittest.TestCase):
    def test_longest_losing_streak(self):
        a = ask_("longest losing streak")
        self.assertIn("3 trades in a row", a.text)
        self.assertEqual(pnls(a), [-120, -80, -200])

    def test_winning_streak(self):
        self.assertIn("1 trade", ask_("longest winning streak").text)


class EverydayWording(unittest.TestCase):
    def test_one_trade_when_one_is_asked_for(self):
        self.assertEqual(pnls(ask_("what's my best trade")), [500])
        self.assertEqual(pnls(ask_("biggest loss ever")), [-412])

    def test_two_figures_at_once(self):
        a = ask_("average win vs average loss")
        self.assertIn("Average win: +$300.00", a.text)
        self.assertIn("Average loss: −$205.08", a.text)

    def test_where_I_lose_the_most(self):
        a = ask_("which day of the week do I lose the most")
        self.assertIn("worst weekday", a.text)
        self.assertIn("Thursday", a.text)

    def test_rules_when_I_dont(self):
        a = ask_("win rate when I follow my rules vs when I don't")
        self.assertEqual([(g.label, g.value) for g in a.groups], [("Rules followed", "57%"), ("Rules broken", "0%")])

    def test_a_tag_by_its_first_word(self):
        self.assertIn("−$200.00", ask_("what does FOMO cost me").text)

    def test_which_mistake_costs_the_most(self):
        a = ask_("which mistake costs me the most")
        self.assertIn("FOMO entry", a.text)
        self.assertNotIn("No mistake", [g.label for g in a.groups])

    def test_when_do_I_trade_best(self):
        self.assertIn("9 am", ask_("when do I trade best").text)

    def test_a_summary(self):
        self.assertIn("11 trades", ask_("give me a summary").text)

    def test_longest_trade(self):
        a = ask_("longest trade")
        self.assertEqual(len(a.trades), 1)
        self.assertEqual(a.trades[0].extra, "2 h 10 min")

    def test_ratings(self):
        rated = ask.Journal([trade("2026-12-02", "MGC", 90, quality=5), trade("2026-12-02", "MGC", -40, quality=3)],
                            {}, [], [], TODAY)
        self.assertEqual(pnls(ask_("trades rated 5 stars", rated)), [90])
        self.assertEqual(sorted(pnls(ask_("3+ stars", rated))), [-40, 90])

    def test_a_figure_nobody_filled_in(self):
        self.assertIn("None of these", ask_("what's my average rr").text)


class NothingLeavesThePC(unittest.TestCase):
    def test_no_network(self):   # (and no AI anywhere in the app: test_no_ai.py)
        source = (TESTS.parent / "ask.py").read_text(encoding="utf-8").lower()
        for word in ("http", "socket", "urllib", "requests", "subprocess"):
            self.assertNotIn(word, source, word)


class WhatItCantDo(unittest.TestCase):
    def test_nonsense_is_not_guessed_at(self):
        a = ask_("banana pancakes")
        self.assertFalse(a.understood)
        self.assertTrue(ask.SUGGESTIONS)

    def test_why_is_named_as_not_used(self):
        a = ask_("why do I keep losing on fridays")
        self.assertTrue(a.understood)
        self.assertTrue(any("“why”" in n for n in a.notes), a.notes)

    def test_may_is_only_a_month_where_a_month_fits(self):
        self.assertNotIn("May", ask_("may I see my wins").read_as)
        self.assertIn("May", ask_("trades in may").read_as)

    def test_nothing_matches(self):
        self.assertEqual(ask_("trades on 25 dec").text, "No trades match that.")

    def test_an_empty_journal(self):
        empty = ask.Journal([], {}, [], [], TODAY)
        self.assertEqual(ask_("biggest losses", empty).text, "There are no trades in the journal yet.")

    def test_a_blank_question(self):
        self.assertFalse(ask_("  ").understood)

    def test_every_suggestion_is_understood(self):
        for s in ask.SUGGESTIONS:
            a = ask_(s)
            self.assertTrue(a.understood, s)
            self.assertFalse([n for n in a.notes if n.startswith("Not used")], (s, a.notes))


def default_tags_journal(trades: list[Trade]) -> ask.Journal:
    """A new person's journal: the built-in mistake tags (config.DEFAULT_TAGS), and `trades`."""
    import config
    names = [n for groups in config.DEFAULT_TAGS.values() for names in groups.values() for n in names]
    tags = {100 + i: Tag(100 + i, config.MISTAKE_CATEGORY, n) for i, n in enumerate(names)}
    return ask.Journal(trades, tags, [Account(1, "Main", 50000)], ["Breakout"], TODAY)


def tag_id(journal: ask.Journal, name: str) -> int:
    return next(i for i, t in journal.tags.items() if t.name == name)


class SessionOpens(unittest.TestCase):
    """C1: "the London open" is a session, not the open (unclosed) trades."""

    def test_london_open_is_the_london_session(self):
        a = ask_("How did I do at the London open?")
        self.assertNotIn("open trades", a.read_as)
        self.assertIn("London session", a.read_as)
        self.assertEqual(a.text, ask_("How did I do in the London session?").text)

    def test_new_york_open_this_month(self):
        a = ask_("How did I do at the New York open this month?")
        self.assertNotIn("open trades", a.read_as)
        self.assertEqual(a.text, ask_("How did I do in the New York session this month?").text)
        self.assertNotIn(TRADES[11].id, [r.id for r in a.trades])

    def test_open_on_its_own_is_still_the_open_trades(self):
        self.assertIn("open trades", ask_("what's still open").read_as)


class Negations(unittest.TestCase):
    """C2: "not", "didn't", "without" and "no" turn the filter after them around, and are never dropped silently."""

    def test_did_not_follow_my_rules(self):
        a = ask_("trades where I did not follow my rules")
        self.assertIn("rules broken", a.read_as)
        self.assertEqual(sorted(pnls(a)), [-412, -200, -120])

    def test_dont_follow_the_rules(self):
        a = ask_("how much do I lose when I don't follow the rules")
        self.assertIn("rules broken", a.read_as)
        self.assertNotIn("rules followed", a.read_as)
        self.assertIn("−$732.00", a.text)

    def test_without_a_mistake(self):
        a = ask_("win rate on trades without a mistake")
        self.assertIn("no mistake tags", a.read_as)
        self.assertIn("50%", a.text)              # 4 wins, 4 losses (and a break-even) without a mistake tag

    def test_not_stopped_out(self):
        a = ask_("win rate on trades that were not stopped out")
        self.assertIn("not hit stop loss", a.read_as)
        self.assertIn("67%", a.text)              # 4 wins, 2 losses

    def test_didnt_hit_target(self):
        a = ask_("how much did I make on trades that didn't hit target")
        self.assertIn("not hit take profit", a.read_as)
        self.assertIn("−$780.50", a.text)

    def test_not_on_fridays(self):
        a = ask_("trades not on fridays")
        self.assertIn("not Fridays", a.read_as)
        self.assertEqual(len(pnls(a)), 6)

    def test_a_negation_that_fits_nothing_is_named(self):
        a = ask_("is my win rate not great")
        self.assertTrue(any("“not”" in n for n in a.notes), a.notes)


class BuiltInTags(unittest.TestCase):
    """C3, C4: a word of a built-in tag doesn't take a word that has its own meaning, unless the whole name is said."""

    def setUp(self):
        self.j = default_tags_journal([])
        held = tag_id(self.j, "Held too long")
        self.j.trades = [trade("2026-12-01", "MGC", 100, exit_outcome="manual"),
                         trade("2026-12-02", "MGC", -50, exit_outcome="manual"),
                         trade("2026-12-03", "MGC", 200, exit_outcome="tp"),
                         trade("2026-12-04", "MGC", -120, side="short", tags={held}),
                         trade("2026-12-07", "MGC", -412, side="short", tags={held})]

    def test_closed_manually_is_how_it_ended(self):
        a = ask_("how much did I make on trades I closed manually", self.j)
        self.assertNotIn("Closed trade for no reason", a.read_as)
        self.assertIn("+$50.00 over 2 trades", a.text)

    def test_closed_early_is_how_it_ended(self):
        a = ask_("what's my win rate when I closed early", self.j)
        self.assertNotIn("Closed trade for no reason", a.read_as)
        self.assertIn("closed manually", a.read_as)
        self.assertIn("50%", a.text)

    def test_the_whole_tag_name_still_finds_the_tag(self):
        self.assertIn("Closed trade for no reason", ask_("trades tagged closed trade for no reason", self.j).read_as)

    def test_held_too_long(self):
        a = ask_("How much did I lose on trades where I held too long", self.j)
        self.assertIn("Held too long", a.read_as)
        self.assertNotIn("long", a.read_as.replace("Held too long", ""))     # not the long side
        self.assertNotIn("time in a trade", a.read_as)
        self.assertIn("−$532.00 over 2 trades", a.text)


class OutcomeWords(unittest.TestCase):
    """C5, C16: "trades that lost money", "trades where I lost", "winning vs losing" pick the trades."""

    def test_trades_that_made_money(self):
        self.assertEqual(ask_("How many trades made money this month?").text, "2 trades.")

    def test_trades_that_lost_money(self):
        self.assertEqual(ask_("how many trades lost money").text, "6 trades.")

    def test_trades_where_I_lost(self):
        a = ask_("show me trades where I lost")
        self.assertIn("losses", a.read_as)
        self.assertTrue(a.text.startswith("6 trades"), a.text)

    def test_where_do_I_lose_the_most_is_still_a_ranking(self):
        a = ask_("which day of the week do I lose the most")
        self.assertIn("worst weekday", a.text)

    def test_winning_vs_losing_trades(self):
        a = ask_("winning vs losing trades")
        self.assertEqual([g.label for g in a.groups], ["Wins", "Losses"])


class Days(unittest.TestCase):
    """C6: a losing or winning day is one whose net is below or above zero."""

    def test_biggest_losing_day(self):
        a = ask_("What was my biggest losing day?")
        self.assertIn("1 Dec 2026", a.text)
        self.assertIn("−$318.50", a.text)

    def test_biggest_winning_day_leaves_a_red_day_out(self):
        a = ask_("biggest winning day")
        self.assertIn("8 Dec 2026", a.text)
        self.assertNotIn("+$150.00", [g.value for g in a.groups])

    def test_how_many_losing_days(self):
        a = ask_("how many losing days did I have")
        self.assertIn("5 losing days", a.text)    # 6 Nov, 13 Nov, 1 Dec, 3 Dec (net −262), 7 Dec


class TimeWords(unittest.TestCase):
    """C7, C8, C9, C17: ranges, two times that narrow each other, relative words, numeric dates and bare hours."""

    def test_between_two_dates(self):
        a = ask_("How much did I make between 1 nov and 15 nov?")
        self.assertFalse(a.groups)
        self.assertIn("−$150.00 over 4 trades", a.text)

    def test_november_this_year(self):
        a = ask_("How much did I make in November this year?")
        self.assertFalse(a.groups)
        self.assertIn("+$150.00 over 5 trades", a.text)

    def test_last_year_in_march(self):
        a = ask_("how much did I make last year in March")
        self.assertIn("March 2025", a.read_as)
        self.assertEqual(a.text, "No trades match that.")

    def test_two_months_said_as_a_comparison_still_compare(self):
        self.assertEqual(len(ask_("this month vs last month").groups), 2)

    def test_past_month(self):
        a = ask_("How much did I make in the past month?")
        self.assertIn("−$80.50 over 8 trades", a.text)

    def test_two_weeks_ago(self):
        a = ask_("How much did I make 2 weeks ago")
        self.assertIn("23 Nov 2026", a.read_as)
        self.assertEqual(a.text, "No trades match that.")

    def test_since_monday(self):
        self.assertIn("+$400.00 over 2 trades", ask_("How much have I made since Monday?").text)

    def test_last_friday(self):
        a = ask_("How did I do last Friday?")
        self.assertIn("4 Dec 2026", a.read_as)
        self.assertEqual([r.id for r in a.trades], [TRADES[8].id])

    def test_last_december(self):
        self.assertIn("December 2025", ask_("How did I do last December?").read_as)

    def test_this_morning(self):
        a = ask_("How did I do this morning?")
        self.assertIn("today", a.read_as)
        self.assertIn("in the morning", a.read_as)

    def test_since_last_week(self):
        self.assertIn("−$180.50 over 6 trades", ask_("How much have I made since last week").text)

    def test_before_november(self):
        a = ask_("trades before november")
        self.assertIn("before 1 Nov 2026", a.read_as)
        self.assertEqual(a.text, "No trades match that.")

    def test_a_date_written_with_slashes(self):
        self.assertEqual(sorted(pnls(ask_("how did I do on 13/11"))), [-200])
        self.assertEqual(sorted(pnls(ask_("how did I do on 11/13"))), [-200])

    def test_a_date_that_could_be_either_way_round_is_not_guessed(self):
        a = ask_("How did I do on 12/3")
        self.assertIn("12/3", a.text)
        self.assertFalse(a.trades)

    def test_a_bare_hour(self):
        a = ask_("trades after 10")
        self.assertIn("after 10 am", a.read_as)
        self.assertEqual(len(pnls(a)), 7)

    def test_a_number_that_meant_nothing_is_named(self):
        a = ask_("win rate 12345")
        self.assertTrue(any("“12345”" in n for n in a.notes), a.notes)


class Rankings(unittest.TestCase):
    """C10, C11, C12: biggest average loss, most losses, smallest loss / win."""

    def test_biggest_average_loss(self):
        a = ask_("Which symbol has the biggest average loss?")
        self.assertIn("MGC", a.text)
        self.assertIn("−$237.33", a.text)

    def test_smallest_average_loss(self):
        self.assertIn("MNQ", ask_("which symbol has the lowest average loss").text)

    def test_most_losses(self):
        a = ask_("Which day did I have the most losses?")
        self.assertIn("6 Nov 2026", a.text)
        self.assertIn("2 trades", a.text)

    def test_trade_the_most(self):
        a = ask_("Which weekday do I trade the most?")
        self.assertIn("Friday", a.text)
        self.assertIn("5 trades", a.text)

    def test_smallest_loss(self):
        self.assertEqual(pnls(ask_("What was my smallest loss?")), [-80])

    def test_smallest_win(self):
        self.assertEqual(pnls(ask_("what was my smallest win")), [150])

    def test_smallest_losses_this_month(self):
        self.assertEqual(pnls(ask_("smallest losses this month")), [-100, -318.5, -412])


class OneTrade(unittest.TestCase):
    """C13, C14, C15, C22."""

    def test_current_streak_after_a_break_even(self):
        j = ask.Journal([trade("2026-12-01", "MGC", 100), trade("2026-12-02", "MGC", -50),
                         trade("2026-12-03", "MGC", -50), trade("2026-12-04", "MGC", 0)], {}, [], [], TODAY)
        a = ask_("what's my current streak", j)
        self.assertNotIn("You're on 2 losses", a.text)
        self.assertIn("break-even", a.text)

    def test_last_trade_is_one_trade(self):
        a = ask_("what was my last trade")
        self.assertEqual([r.id for r in a.trades], [TRADES[10].id])

    def test_first_trade_is_one_trade(self):
        self.assertEqual([r.id for r in ask_("first trade").trades], [TRADES[0].id])

    def test_reduced_risk_trades(self):
        j = ask.Journal([trade("2026-12-01", "MGC", 100, reduced_risk=True), trade("2026-12-02", "MGC", -50)],
                        {}, [], [], TODAY)
        a = ask_("How much did I make on reduced risk trades", j)
        self.assertIn("reduced risk", a.read_as)
        self.assertIn("+$100.00 over 1 trade", a.text)

    def test_open_trades_are_shown_as_open(self):
        a = ask_("open trades")
        self.assertNotIn("break-even", a.text)
        self.assertIn("open", a.text)
        self.assertTrue(a.trades[0].is_open)
        self.assertIn("Open", a.trades[0].label)
        many = ask_("how many open trades")
        self.assertNotIn("break-even", " ".join([many.text] + many.notes))


def not_used(a: ask.Answer) -> list[str]:
    return [n for n in a.notes if n.startswith("Not used")]


class CloseWordings(unittest.TestCase):
    """Second pass on C1, C2, C4, C5, C6, C8, C9, C11, C12, C14, C15, C16: wordings close to the ones fixed first."""

    def test_london_open_trades_are_the_session(self):                                       # C1
        a = ask_("win rate on london open trades")
        self.assertNotIn("open trades", a.read_as)
        self.assertIn("London session", a.read_as)
        self.assertEqual(a.text, ask_("win rate in the london session").text)
        b = ask_("New York open trades this week")
        self.assertNotIn("open trades", b.read_as)
        self.assertIn("New York session", b.read_as)
        self.assertIn("open trades", ask_("show me the open trades").read_as)

    def test_not_counting_a_tag(self):                                                          # C2
        a = ask_("how much did I make in november not counting fomo trades")
        self.assertIn("not FOMO entry", a.read_as)
        self.assertIn("+$350.00 over 4 trades", a.text)
        self.assertFalse(not_used(a), a.notes)
        self.assertIn("not Revenge trade", ask_("p/l apart from my revenge trades").read_as)

    def test_didnt_break_my_rules(self):                                                        # C2
        a = ask_("trades where I didn't break my rules")
        self.assertIn("rules followed", a.read_as)
        self.assertEqual(len(a.trades), 8)

    def test_held_too_long_said_other_ways(self):                                               # C4
        j = BuiltInTags()
        j.setUp()
        a = ask_("held trades too long", j.j)
        self.assertEqual(a.read_as.split(" · ")[0], "Held too long")
        self.assertEqual(sorted(pnls(a)), [-412, -120])
        b = ask_("how much did i lose holding too long", j.j)
        self.assertIn("Held too long", b.read_as)
        self.assertIn("−$532.00 over 2 trades", b.text)
        self.assertIn("not Held too long", ask_("trades I didn't hold too long", j.j).read_as)

    def test_how_many_trades_did_I_lose(self):                                                  # C5
        self.assertEqual(ask_("how many trades did I lose").text, "6 trades.")
        self.assertEqual(ask_("how many trades did I win this month").text, "2 trades.")
        self.assertEqual(ask_("how many times did I lose money on gold").text, "3 trades.")

    def test_how_many_days_did_I_lose_money(self):                                              # C6
        self.assertTrue(ask_("how many days did I lose money").text.startswith("5 losing days"))
        self.assertTrue(ask_("how many days did I make money").text.startswith("3 winning days"))

    def test_winning_vs_losing_days(self):                                                      # C6, C16
        a = ask_("winning vs losing days")
        self.assertEqual([g.label for g in a.groups], ["Winning days", "Losing days"])
        self.assertEqual([g.net for g in a.groups], [1050, -1080.5])
        self.assertIn("3 winning days", a.text)
        self.assertIn("5 losing days", a.text)
        self.assertEqual([g.label for g in ask_("red days vs green days").groups], ["Winning days", "Losing days"])

    def test_a_month_this_year_vs_last_year(self):                                              # C8
        j = ask.Journal(TRADES + [trade("2025-11-10", "MGC", 90), trade("2025-12-02", "MGC", -40)], J.tags,
                        J.accounts, J.strategies, TODAY)
        a = ask_("november this year vs last year", j)
        self.assertEqual([(g.label, g.net) for g in a.groups], [("November 2026", 150), ("November 2025", 90)])
        self.assertIn("November 2026: +$150.00 against November 2025: +$90.00", a.text)
        b = ask_("december this year vs last year", j)
        self.assertEqual([(g.label, g.net) for g in b.groups], [("December 2026", -180.5), ("December 2025", -40)])

    def test_since_last_friday(self):                                                           # C9
        a = ask_("since last friday")
        self.assertIn("since 4 Dec 2026", a.read_as)
        self.assertEqual(sorted(pnls(a)), [-100, 0, 500])
        self.assertFalse(not_used(a), a.notes)

    def test_the_one_before_last(self):                                                         # C9
        self.assertIn("week of 23 Nov 2026", ask_("the week before last").read_as)
        a = ask_("the friday before last")
        self.assertIn("27 Nov 2026", a.read_as)
        self.assertEqual(a.text, "No trades match that.")
        self.assertIn("October 2026", ask_("the month before last").read_as)
        self.assertEqual(pnls(ask_("the day before yesterday")), [-100])

    def test_last_months_win_rate(self):                                                        # C9
        a = ask_("last month's win rate")
        self.assertIn("November 2026", a.read_as)
        self.assertIn("40%", a.text)
        self.assertIn("+$400.00", ask_("this week's p/l").text)

    def test_which_strategy_do_I_use_the_most(self):                                            # C11
        a = ask_("which strategy do I use the most")
        self.assertIn("Breakout", a.text)
        self.assertIn("8 trades", a.text)
        self.assertFalse(not_used(a), a.notes)

    def test_a_number_before_smallest(self):                                                    # C12
        a = ask_("my 3 smallest losses")
        self.assertEqual(pnls(a), [-80, -100, -120])
        self.assertFalse(not_used(a), a.notes)

    def test_my_last_win(self):                                                                 # C14
        self.assertEqual(pnls(ask_("my last win")), [500])
        self.assertEqual(ask_("my last win on mnq").text, "No trades match that.")
        a = ask_("my last win last week")
        self.assertEqual(pnls(a), [150])
        self.assertTrue(a.text.startswith("Your last win was on 3 Dec 2026"), a.text)

    def test_reduced_my_risk(self):                                                             # C15
        j = ask.Journal([trade("2026-12-01", "MGC", 100, reduced_risk=True), trade("2026-12-02", "MGC", -50)],
                        {}, [], [], TODAY)
        for q in ("trades where I reduced my risk", "trades where I lowered my risk", "trades where I cut my risk"):
            a = ask_(q, j)
            self.assertIn("reduced risk", a.read_as, q)
            self.assertEqual(pnls(a), [100], q)
        a = ask_("reduced risk vs full risk", j)
        self.assertEqual([(g.label, g.net) for g in a.groups], [("Reduced risk", 100), ("Full risk", -50)])

    def test_winning_vs_losing_said_bare(self):                                                 # C16
        a = ask_("average hold on winning vs losing")
        self.assertEqual([(g.label, g.value) for g in a.groups], [("Wins", "2 h 10 min"), ("Losses", "38 min")])
        b = ask_("winning vs losing")
        self.assertTrue(b.understood)
        self.assertEqual([g.label for g in b.groups], ["Wins", "Losses"])


class WaysOfSpeaking(unittest.TestCase):
    """Regressions from the first pass: words that only frame a question are not named as unused, and "never" in a
    statement ("I never trade on Fridays, right?") does not turn the question around."""

    def test_framing_words_are_not_named(self):
        for q in ("difference between longs and shorts", "no trades this week?", "not sure, show my worst trades",
                  "how did I do after lunch"):
            a = ask_(q)
            self.assertTrue(a.understood, q)
            self.assertFalse(not_used(a), (q, a.notes))
        self.assertIn("after 1:30 pm", ask_("how did I do after lunch").read_as)
        self.assertEqual(len(ask_("difference between longs and shorts").groups), 2)

    def test_never_in_a_statement(self):
        a = ask_("I never trade on fridays right?")
        self.assertNotIn("not Fridays", a.read_as)
        self.assertEqual(len(a.trades), 5)
        self.assertTrue(any("“never”" in n for n in a.notes), a.notes)
        self.assertIn("not hit stop loss", ask_("trades where I never got stopped out").read_as)


class SecondRound(unittest.TestCase):
    """What was still read wrong after the second pass (C2, C4, C8, C9, C11, C14, and a tag said with a word left
    out): each fix covers the whole family of wordings, not one phrase."""

    def ids(self, a: ask.Answer) -> list[int]:
        return [r.id for r in a.trades]

    # C2: "stop loss" is the stop, never a losing trade; a negator turns the whole phrase around, wherever it stands
    def test_stop_loss_is_not_a_loss(self):                                                     # C2
        for q in ("trades that didn't hit stop loss", "did not hit my stop loss", "never hit stop loss",
                  "trades where my stop didn't get hit", "trades that were never stopped out",
                  "trades where my stop loss was not hit"):
            a = ask_(q)
            self.assertEqual(a.read_as.split(" · ")[0], "not hit stop loss", q)
            self.assertNotIn("losses", a.read_as, q)
            self.assertEqual(len(a.trades), 7, q)                # 11 closed trades, 4 of them stopped out
            self.assertFalse(not_used(a), (q, a.notes))
        a = ask_("losses that didn't hit my stop")                  # a loss asked for in its own word still counts
        self.assertEqual(sorted(pnls(a)), [-318.5, -120])
        self.assertIn("hit stop loss", ask_("how often do I hit my stop loss").read_as)
        self.assertIn("hit take profit", ask_("win rate when I reach my take profit").read_as)
        self.assertNotIn("P/L", ask_("win rate when I reach my take profit").read_as)

    def test_the_stop_or_target_as_a_kind_of_trade(self):                                       # C2
        a = ask_("stop loss vs take profit")
        self.assertEqual([(g.label, g.trades) for g in a.groups], [("Hit stop loss", 4), ("Hit take profit", 2)])
        b = ask_("average loss on stop loss trades")
        self.assertIn("hit stop loss", b.read_as)
        self.assertIn("−$198.00, over 4 trades", b.text)

    def test_close_manually_in_any_form_turned_around(self):                                    # C2
        j = BuiltInTags()
        j.setUp()
        a = ask_("win rate on trades I didn't close manually", j.j)
        self.assertIn("not closed manually", a.read_as)
        self.assertIn("33%, over 3 trades", a.text)
        self.assertFalse(not_used(a), a.notes)
        for q in ("trades I closed by hand", "closing it manually", "trades I exited early", "manually closed trades"):
            self.assertEqual(sorted(pnls(ask_(q, j.j))), [-50, 100], q)

    def test_never_where_it_says_which_trades(self):                                            # C2
        a = ask_("where did I never follow my rules")
        self.assertIn("rules broken", a.read_as)
        self.assertNotIn("rules followed", a.read_as)
        self.assertEqual(sorted(pnls(a)), [-412, -200, -120])
        self.assertFalse(not_used(a), a.notes)
        b = ask_("I never trade on fridays right?")              # still a statement to check, not "not Fridays"
        self.assertIn("Fridays", b.read_as)
        self.assertNotIn("not Fridays", b.read_as)

    # C4 and the "closed for no reason" regression: a tag said with small words added or left out
    def test_held_on_too_long(self):                                                            # C4
        j = BuiltInTags()
        j.setUp()
        for q in ("how much did I lose when I held on too long", "held onto them too long",
                  "how much did I lose holding on to trades too long"):
            a = ask_(q, j.j)
            self.assertEqual(a.read_as.split(" · ")[0], "Held too long", q)
            self.assertNotIn("time in a trade", a.read_as, q)
            self.assertEqual(sorted(pnls(a)), [-412, -120], q)
            self.assertFalse(not_used(a), (q, a.notes))

    def test_a_tag_said_with_a_small_word_left_out(self):                                       # regression
        j = default_tags_journal([])
        closed = tag_id(j, "Closed trade for no reason")
        j.trades = [trade("2026-12-01", "MGC", 100, exit_outcome="manual"),
                    trade("2026-12-02", "MGC", -50, exit_outcome="manual", tags={closed}),
                    trade("2026-12-03", "MGC", 200, exit_outcome="tp")]
        for q in ("how much did I lose on trades I closed for no reason", "closed a trade for no reason",
                  "trades closed for no reason"):
            a = ask_(q, j)
            self.assertEqual(a.read_as.split(" · ")[0], "Closed trade for no reason", q)
            self.assertEqual(pnls(a), [-50], q)
            self.assertFalse(not_used(a), (q, a.notes))
        a = ask_("trades I closed manually", j)                     # without "no reason" it is how the trade ended
        self.assertNotIn("Closed trade for no reason", a.read_as)
        self.assertEqual(sorted(pnls(a)), [-50, 100])
        self.assertIn("Moved stop loss", ask_("trades where I moved my stop loss", j).read_as)

    # C8: a time said once narrows every compared time
    def test_a_time_said_once_narrows_both_sides(self):                                         # C8
        a = ask_("november vs december this year")
        self.assertEqual([(g.label, g.net) for g in a.groups], [("November 2026", 150), ("December 2026", -180.5)])
        self.assertNotIn("vs 2026", a.read_as)
        j = ask.Journal(TRADES + [trade("2025-11-10", "MGC", 90), trade("2025-12-02", "MGC", -40)], J.tags,
                        J.accounts, J.strategies, TODAY)
        b = ask_("november vs december last year", j)
        self.assertEqual([(g.label, g.net) for g in b.groups], [("November 2025", 90), ("December 2025", -40)])
        self.assertEqual(len(ask_("this year: november or december").groups), 2)
        self.assertEqual(len(ask_("this month vs last month").groups), 2)      # two times alone still compare

    # C9: the start or end of a time, a counted run of weekdays, a day of the month, and nothing dropped silently
    def test_since_the_start_of_the_month(self):                                                # C9
        a = ask_("how much did I make since the start of the month")
        self.assertIn("since 1 Dec 2026", a.read_as)
        self.assertIn("−$180.50 over 6 trades", a.text)
        self.assertFalse(not_used(a), a.notes)
        self.assertIn("since 1 Nov 2026", ask_("since the beginning of last month").read_as)
        self.assertIn("since 7 Dec 2026", ask_("since the start of the week").read_as)
        self.assertEqual(len(ask_("trades from the beginning of november").trades), 11)
        self.assertEqual(sorted(pnls(ask_("trades before the start of december"))), [-200, -120, -80, 250, 300])
        self.assertEqual(len(ask_("until the end of november").trades), 5)

    def test_the_last_few_weekdays(self):                                                       # C9
        a = ask_("how did I do the last 2 fridays")
        self.assertIn("27 Nov 2026 to 4 Dec 2026", a.read_as)
        self.assertIn("Fridays", a.read_as)
        self.assertEqual(self.ids(a), [TRADES[8].id])
        self.assertEqual(self.ids(ask_("my last two mondays")), [TRADES[9].id])
        self.assertEqual(len(ask_("the last 3 fridays").trades), 2)                  # 20 Nov and 4 Dec
        self.assertIn("the last 2 weeks", ask_("the last couple of weeks").read_as)

    def test_a_day_of_the_month(self):                                                          # C9
        self.assertEqual(sorted(pnls(ask_("how did I do on the 3rd"))), [-412, 150])
        self.assertIn("since 1 Dec 2026", ask_("since the 1st").read_as)
        self.assertIn("before 20 Nov 2026", ask_("trades before the 20th").read_as)   # the 20th still to come

    def test_a_time_it_cannot_place_is_named(self):                                             # C9
        a = ask_("how did I do at the start of the month")     # which days isn't said: not quietly all time
        self.assertTrue(any("“start”" in n and "“month”" in n for n in not_used(a)), a.notes)

    # C11: "trade the most" counts, and says by what
    def test_what_do_I_trade_the_most(self):                                                    # C11
        a = ask_("what do I trade the most")
        self.assertEqual(a.text, ask_("what symbol do I trade the most").text)
        self.assertIn("MGC: 7 trades", a.text)
        self.assertFalse(a.trades)
        self.assertIn("Breakout: 8 trades", ask_("what do I use the most").text)
        self.assertIn("MNQ: 4 trades", ask_("what do I trade the least").text)
        b = ask_("most trades")                                 # nothing to count by: said, not a list of best trades
        self.assertIn("can't tell what to count by", b.text)
        self.assertFalse(b.trades)
        c = ask_("did I trade more on mondays or fridays")
        self.assertEqual([(g.label, g.value) for g in c.groups], [("Mondays", "2 trades"), ("Fridays", "5 trades")])
        self.assertIn("FOMO entry", ask_("what's my most common mistake").text)

    # C14: "most recent" is the newest, never the best (the newest trade here is not the best one)
    def test_most_recent_is_the_newest(self):                                                   # C14
        j = ask.Journal([trade("2026-12-01", "MGC", 500), trade("2026-12-05", "MGC", 100),
                         trade("2026-12-07", "MGC", -50), trade("2026-12-08", "MGC", 20)], {}, [], [], TODAY)
        self.assertEqual(pnls(ask_("what was my most recent trade", j)), [20])
        self.assertTrue(ask_("what was my most recent trade", j).text.startswith("Your last trade"))
        self.assertEqual(pnls(ask_("my most recent win", j)), [20])
        self.assertEqual(pnls(ask_("my most recent loss", j)), [-50])
        self.assertEqual(pnls(ask_("my 3 most recent trades", j)), [20, -50, 100])
        self.assertEqual(pnls(ask_("most recent trades", j)), [20, -50, 100, 500])
        self.assertEqual(pnls(ask_("how did I do on my most recent trade", j)), [20])
        self.assertEqual(pnls(ask_("least recent trade", j)), [500])
        self.assertEqual(pnls(ask_("my best trade", j)), [500])                  # "best" is still the best

    def test_a_question_it_cant_read_names_its_words(self):
        a = ask_("banana pancakes")
        self.assertFalse(a.understood)
        self.assertTrue(any("“banana”" in n and "“pancakes”" in n for n in a.notes), a.notes)
        self.assertTrue(any("“stop loss”" in n for n in ask_("trades without a stop loss").notes))


class ThirdRound(unittest.TestCase):
    """What was still read wrong after the second round: a tag with any few words between its words (C4), the size of
    a stop, a part of a named time, a day of the month in words, "the last year", trading days, and words read that
    asked for nothing (C9)."""

    def setUp(self):
        built = BuiltInTags()
        built.setUp()
        self.held = built.j                     # "Held too long" on two losing shorts (−412, −120)
        self.j = default_tags_journal([])
        closed, moved = tag_id(self.j, "Closed trade for no reason"), tag_id(self.j, "Moved stop loss")
        self.j.trades = [trade("2026-12-01", "MGC", 100, exit_outcome="manual"),
                         trade("2026-12-02", "MGC", -50, exit_outcome="manual", tags={closed}),
                         trade("2026-12-03", "MGC", 200, exit_outcome="tp", tags={moved}),
                         trade("2026-12-04", "MGC", -80, exit_outcome="sl")]

    # C4: any few small words, and a word that says which trades, may stand between a tag's words
    def test_held_too_long_with_words_between(self):                                            # C4
        for q in ("trades I held for too long", "when I held for too long", "held trades for too long",
                  "how much did I lose when I held them for too long", "held them a bit too long",
                  "held my position way too long"):
            a = ask_(q, self.held)
            self.assertEqual(a.read_as.split(" · ")[0], "Held too long", q)
            self.assertNotIn("long", a.read_as.split(" · "), q)       # not the long side
            self.assertNotIn("time in a trade", a.read_as, q)
            self.assertEqual(sorted(pnls(a)), [-412, -120], q)
            self.assertFalse(not_used(a), (q, a.notes))

    def test_a_word_between_that_says_which_trades_still_counts(self):                         # C4
        a = ask_("when I held a loser too long", self.held)
        self.assertEqual(a.read_as.split(" · ")[:2], ["Held too long", "losses"])
        self.assertEqual(sorted(pnls(a)), [-412, -120])
        b = ask_("when I held a winner too long", self.held)
        self.assertEqual(b.read_as.split(" · ")[:2], ["Held too long", "wins"])
        self.assertEqual(b.text, "No trades match that.")
        self.assertEqual(ask_("exited a winner too early", self.j).read_as.split(" · ")[:2],
                         ["Exited too early", "wins"])
        c = ask_("I closed a winner for no reason", self.j)
        self.assertEqual(c.read_as.split(" · ")[:2], ["Closed trade for no reason", "wins"])
        self.assertFalse(not_used(c), c.notes)

    def test_closed_for_no_reason_with_words_between(self):                                     # regression
        for q in ("trades I closed early for no reason", "closed this one for no reason"):
            a = ask_(q, self.j)
            self.assertEqual(a.read_as.split(" · ")[0], "Closed trade for no reason", q)
            self.assertEqual(pnls(a), [-50], q)
            self.assertFalse(not_used(a), (q, a.notes))
        self.assertEqual(sorted(pnls(ask_("trades I closed manually", self.j))), [-50, 100])

    def test_a_stop_said_short_is_the_stop_loss_tag(self):                                      # regression
        for q, label in (("moved my stop", "Moved stop loss"), ("when I moved stops", "Moved stop loss"),
                         ("trades where I never moved my stop", "not Moved stop loss")):
            a = ask_(q, self.j)
            self.assertEqual(a.read_as.split(" · ")[0], label, q)
            self.assertFalse(not_used(a), (q, a.notes))

    # The size of a stop is the risk taken to it: never the best trades, never a losing trade
    def test_the_size_of_a_stop(self):                                                          # regression
        for q in ("how big is my average stop loss", "how wide are my stops", "what's my usual stop size"):
            a = ask_(q)
            self.assertIn("average risk", a.read_as, q)
            self.assertIn("Average risk: $100.00, over 11 trades", a.text, q)
            self.assertNotIn("best", a.text, q)
            self.assertFalse(not_used(a), (q, a.notes))
        j = ask.Journal([trade("2026-12-01", "MGC", 100, risk=50), trade("2026-12-02", "MGC", -200, risk=200),
                         trade("2026-12-03", "MGC", 30, risk=120)], {}, [], [], TODAY)
        a = ask_("what's my biggest stop loss", j)
        self.assertEqual(pnls(a), [-200])
        self.assertIn("biggest stop", a.text)
        self.assertEqual(pnls(ask_("my 2 tightest stops", j)), [100, 30])
        self.assertIn("hit stop loss", ask_("average loss when I hit my stop").read_as)    # a stop hit is still one
        self.assertIn("average loss", ask_("how big is my average loss").read_as)

    # C9: a part of a named time is that part, never the time set against a day somewhere else
    def test_a_part_of_a_named_time(self):                                                      # C9
        for q in ("the last friday of november", "the last friday in november"):
            a = ask_(q)
            self.assertIn("Friday 27 Nov 2026", a.read_as, q)
            self.assertNotIn("vs", a.read_as, q)
            self.assertFalse(a.groups, q)
            self.assertEqual(a.text, "No trades match that.", q)
        self.assertEqual(sorted(pnls(ask_("the first friday of november"))), [-120, -80])
        self.assertEqual(pnls(ask_("how did I do on the second friday of november")), [-200])
        self.assertEqual(pnls(ask_("the first monday of the month")), [-100])
        a = ask_("the last friday of the month")                 # 25 Dec is still to come: the latest so far, said
        self.assertIn("Friday 4 Dec 2026", a.read_as)
        self.assertTrue(any("still to come" in n for n in a.notes), a.notes)
        self.assertIn("since 6 Nov 2026", ask_("since the first friday of november").read_as)
        self.assertIn("3 Nov 2026", ask_("the 3rd of last month").read_as)
        self.assertIn("30 Nov 2026", ask_("the last day of november").read_as)
        self.assertEqual(len(ask_("the first week of december").trades), 5)
        self.assertIn("November 2026 · Fridays", ask_("fridays in november").read_as)
        self.assertIn("Friday 4 Dec 2026", ask_("last friday").read_as)
        b = ask_("my first trade of the month")                  # the month so far, not the first trade ever
        self.assertEqual(pnls(b), [-318.5])
        self.assertFalse(not_used(b), b.notes)
        self.assertIn("Tuesday", ask_("best day of the week").text)             # still a split by weekday

    def test_a_day_of_the_month_in_words(self):                                                 # C9
        for q in ("how did I do on the first", "the first of the month", "december first", "the first of december"):
            a = ask_(q)
            self.assertIn("1 Dec 2026", a.read_as, q)
            self.assertEqual(pnls(a), [-318.5], q)
        self.assertIn("since 1 Dec 2026", ask_("since the first").read_as)
        self.assertEqual(len(ask_("between the first and the third").trades), 3)
        self.assertIn("1 Nov 2026 to 3 Dec 2026", ask_("from the 1st of november to the 3rd of december").read_as)
        self.assertEqual(pnls(ask_("how did I do on the first trade")), [250])      # still the first trade
        self.assertEqual(len(ask_("the first 3 trades").trades), 3)

    def test_the_last_year_is_the_past_twelve_months(self):                                     # C9
        a = ask_("how did I do in the last year")
        self.assertIn("the past year", a.read_as)
        self.assertNotIn("2025", a.read_as)
        self.assertIn("11 trades", a.text)
        self.assertTrue(any("“last year”" in n for n in a.notes), a.notes)
        self.assertIn("2025", ask_("how did I do last year").read_as)            # without "the": the calendar year
        self.assertIn("−$80.50 over 8 trades", ask_("how much did I make over the last month").text)
        self.assertIn("November 2026", ask_("last month").read_as)

    def test_trading_days(self):                                                                # C9
        a = ask_("last 5 trading days")
        self.assertIn("3 Dec 2026 to 9 Dec 2026", a.read_as)
        self.assertEqual(len(a.trades), 5)
        self.assertFalse(not_used(a), a.notes)
        self.assertNotIn("Your last 5 trades", a.text)
        b = ask_("my last 3 days I traded")                        # days with trades: 7, 8 and 9 Dec
        self.assertIn("7 Dec 2026 to 9 Dec 2026", b.read_as)
        self.assertEqual(sorted(pnls(b)), [-100, 500])

    def test_words_read_that_ask_for_nothing_give_a_summary(self):                              # C9
        whole = ask_("how did I do").text
        for q in ("since the start", "all time", "since day one", "closed trades"):
            a = ask_(q)
            self.assertTrue(a.understood, q)
            self.assertIn("all time", a.read_as, q)
            self.assertEqual(a.text, whole, q)
        b = ask_("what about it")                                  # nothing read: every word is named
        self.assertFalse(b.understood)
        self.assertTrue(any("“what”" in n and "“about”" in n for n in not_used(b)), b.notes)


if __name__ == "__main__":
    unittest.main()
