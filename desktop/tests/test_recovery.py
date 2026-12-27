"""Finding a missing stop loss or take profit (recovery.py): the methods in order, the one cross-check every value goes
through, the screenshot reader, and the suggestions on the trade.

Run (from anywhere):
    python -I -B -X utf8 -m unittest discover -s tests -p "test_recovery.py" -v

Nothing here opens the live journal or the network. Every order, price and picture below is made up. The expected numbers
are hand arithmetic: MGC makes $10 a point for each contract.
"""
from __future__ import annotations

import base64
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for _p in (str(TESTS), str(TESTS.parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import test_fill_review_dialog as dialogs  # noqa: E402  (first: it sets the data folder and the one QApplication)
from test_tracking import BUY, CANCELLED, DAY, SELL, WORKING, o, payload  # noqa: E402

from PySide6.QtCore import QBuffer, QRect, Qt  # noqa: E402
from PySide6.QtGui import QColor, QFont, QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QCheckBox, QLabel, QPushButton  # noqa: E402

import fill_review as fs  # noqa: E402
import fill_review_view  # noqa: E402
import journal_view  # noqa: E402
import price_reader  # noqa: E402
import recovery as rec  # noqa: E402
import tracking  # noqa: E402
from db import Trade, TradeImage  # noqa: E402
from fill_review_view import FillReviewDialog  # noqa: E402

setUpModule, tearDownModule = dialogs.setUpModule, dialogs.tearDownModule

LONG = rec.Case(long=True, fills=(4100.0,), entry=4100.0, size=2.0, tick=0.1)
BUY_2, OUT_2 = o(1, BUY, "Market", 2, 4100, "09:00:00"), o(5, SELL, "Market", 2, 4108, "09:30:00")
LONG_ID = 100000000000      # order numbers as long as the broker's: those rise as orders are placed


AT = datetime(2026, 12, 3, 9, 30)


def reading(stop=(), target=(), entry=(), method=rec.SCREENSHOT) -> rec.Reading:
    """Each value is a price, or (price, contracts)."""
    values = []
    for name, found in ((rec.ENTRY, entry), (rec.STOP, stop), (rec.TARGET, target)):
        values += [rec.Value(name, *(v if isinstance(v, tuple) else (v,))) for v in found]
    return rec.Reading(method, tuple(values))


def picture(stop="", entry="", target="", size=(1200, 800)) -> QImage:
    """A made-up chart with coloured price labels on its right-hand axis, as TradingView draws them."""
    img = QImage(*size, QImage.Format_RGB32)
    img.fill(QColor("#131313"))
    p = QPainter(img)
    font = QFont("Segoe UI")
    font.setPixelSize(13)
    p.setFont(font)
    p.setPen(Qt.white)
    for text, colour, y in ((target, "#089981", 200), (entry, "#787b86", 400), (stop, "#f23645", 600)):
        if text:
            box = QRect(size[0] - 66, y, 62, 20)
            p.fillRect(box, QColor(colour))
            p.drawText(box, Qt.AlignCenter, text)
    p.end()
    return img


def result(stop=(), entry=(), target=(), **unreadable) -> price_reader.ReadResult:
    out = price_reader.ReadResult()
    out.values = {"stop": list(stop), "entry": list(entry), "target": list(target)}
    out.unreadable |= unreadable
    return out


# ---- the cross-check -------------------------------------------------------------------------------------------------

class CrossCheck(unittest.TestCase):
    def assertDropped(self, case, read, *why):
        kept, dropped = rec.cross_check(case, read)
        self.assertEqual([v.price for v in kept], [])
        for part in why:
            self.assertTrue(any(part in said for _v, said in dropped), dropped)

    def test_what_can_be_true_passes(self):
        for method in (rec.ORDERS, rec.LABELS, rec.SCREENSHOT):
            read = reading([4095.0], [4110.0], [4100.4], method)      # the drawing's entry is near the fill
            self.assertEqual(rec.cross_check(LONG, read), (list(read.values), []))

    def test_an_entry_that_is_not_near_the_fills(self):
        self.assertDropped(LONG, reading([4095.0], [4110.0], [4103.0]), "the entry it shows (4103) isn’t this trade’s")

    def test_the_wrong_side(self):
        self.assertDropped(LONG, reading([4105.0]), "4105 is on the wrong side of the entry 4100")
        self.assertDropped(LONG, reading((), [4099.0]), "4099 is on the wrong side")
        self.assertDropped(LONG, reading([4100.0]), "wrong side")                  # at the entry is no stop either
        short = rec.Case(False, (4100.0,), 4100.0, 2.0, 0.1)
        self.assertDropped(short, reading([4095.0], [4110.0]), "4095 is on the wrong side", "4110 is on the wrong side")

    def test_a_price_between_ticks(self):
        for method in (rec.ORDERS, rec.SCREENSHOT):
            self.assertDropped(LONG, reading([4095.03], method=method), "4095.03 isn’t a price this contract can have")
        self.assertDropped(rec.Case(True, (29875.25,), 29875.25, 1.0, 0.25), reading([29860.3]), "29860.3 isn’t a price")

    def test_the_average_of_two_stops_may_lie_between_ticks(self):
        value = rec.Value(rec.STOP, 4095.05, 2.0, (4095.0, 4095.1))
        self.assertEqual(rec.cross_check(LONG, rec.Reading(rec.ORDERS, (value,)))[0], [value])

    def test_quantities_that_do_not_add_up(self):
        self.assertDropped(LONG, reading((), [(4105.0, 1), (4110.0, 2)]), "it is for 3 contracts and the trade had 2")
        self.assertDropped(LONG, reading([(4095.0, 3)]), "it is for 3 contracts and the trade had 2")
        self.assertEqual(len(rec.cross_check(LONG, reading([(4095.0, 1)], [(4105.0, 1)]))[0]), 2)    # for a part of it
        self.assertEqual(len(rec.cross_check(LONG, reading((), [(4105.0, 1), (4110.0, 1)]))[0]), 2)
        self.assertEqual(len(rec.cross_check(LONG, reading((), [(4105.0, 1), 4110.0]))[0]), 2)    # one isn't visible

    def test_an_order_is_a_fact_whatever_its_quantity(self):
        for qty in (1, 3):
            self.assertEqual(len(rec.cross_check(LONG, reading([(4095.0, qty)], method=rec.ORDERS))[0]), 1)

    def test_contracts_added_at_another_price(self):
        case = rec.Case(True, (4100.0, 4096.0), 4098.0, 2.0, 0.1)
        self.assertEqual(len(rec.cross_check(case, reading([4099.0], method=rec.ORDERS))[0]), 1)   # set with the first one
        self.assertDropped(case, reading([4099.0]), "4099 is on the wrong side of the entry 4098")   # read: moved, maybe
        case = rec.Case(False, (4100.0, 4104.0), 4102.0, 2.0, 0.1)
        self.assertDropped(case, reading([4101.0]), "4101 is on the wrong side of the entry 4102")
        case = rec.Case(True, (4100.0, 4107.0), 4102.3333, 3.0, 0.1)
        for entry in (4100.0, 4102.3, 4107.0):                            # the drawing can be at any of them
            self.assertEqual(len(rec.cross_check(case, reading([4095.0], [4120.0], [entry]))[0]), 3)
        self.assertDropped(case, reading([4095.0], [4120.0], [4110.0]), "isn’t this trade’s")

    def test_what_is_no_future_moves_more(self):
        case = rec.Case(entry=200.0)
        self.assertEqual(len(rec.cross_check(case, reading([190.0], [230.0], [200.5]))[0]), 3)
        self.assertDropped(case, reading([19.0]), "19 is too far from the entry 200")

    def test_a_misread_first_digit(self):
        self.assertDropped(LONG, reading([1095.0]), "1095 is too far from the entry 4100")

    def test_where_a_moved_stop_ended_is_not_where_it_started(self):
        case = rec.Case(True, (4100.0,), 4100.0, 2.0, 0.1, (4098.0,))
        self.assertDropped(case, reading([4098.0]), "where the moved stop ended")
        self.assertEqual(len(rec.cross_check(case, reading([4095.0]))[0]), 1)

    def test_a_picture_of_a_trade_the_other_way(self):
        says = rec.Reading(rec.SCREENSHOT, reading([4125.0], [4110.0]).values, long=False)
        for read in (says, reading([4125.0], [4110.0])):                     # (no entry label in it)
            self.assertDropped(LONG, read, "the screenshot shows a short and this trade was a long")
        self.assertEqual([v.price for v in rec.cross_check(LONG, reading([4105.0], [4110.0]))[0]], [4110.0])  # moved up
        self.assertEqual([v.price for v in rec.cross_check(LONG, reading([4125.0], [4110.0], [4100.0]))[0]],
                         [4100.0, 4110.0])                                   # it is this trade's: one digit was misread

    def test_another_take_profit_when_the_first_leaves_contracts_without_one(self):
        case = rec.Case(True, (4100.0,), 4100.0, 3.0, 0.1, targets=(4105.0,), uncovered=1.0)
        kept, _dropped = rec.cross_check(case, reading((), [(4105.0, 2), (4120.0, 1)]))
        self.assertEqual([(v.field, v.price) for v in kept], [(rec.MORE, 4120.0)])
        self.assertDropped(case, reading((), [(4120.0, 2)]), "for 2 contracts and only 1 had no take profit")

    def test_with_nothing_known_the_labels_have_to_agree(self):
        self.assertEqual(len(rec.cross_check(rec.Case(), reading([4110.0], [4090.0], [4100.0]))[0]), 3)    # a short
        self.assertDropped(rec.Case(), reading([4110.0], [4120.0], [4100.0]), "on the same side of the entry")


# ---- trying the methods in order ----------------------------------------------------------------------------------

class InOrder(unittest.TestCase):
    def recover(self, *readings, have=()):
        asked = []
        methods = [lambda r=r: asked.append(r.method) or r for r in readings]
        return rec.recover(LONG, methods, have), asked

    def test_stops_once_nothing_is_missing(self):
        found, asked = self.recover(reading([4095.0], [4110.0], method=rec.ORDERS), reading([4094.0], [4111.0]))
        self.assertEqual(asked, [rec.ORDERS])
        self.assertEqual({n: v[0][1].price for n, v in found.values.items()}, {rec.STOP: 4095.0, rec.TARGET: 4110.0})

    def test_goes_on_for_what_is_missing_and_keeps_what_was_found(self):
        found, asked = self.recover(reading((), [4110.0], method=rec.ORDERS), reading([4094.0], [4111.0]))
        self.assertEqual(asked, [rec.ORDERS, rec.SCREENSHOT])
        self.assertEqual({n: (v[0][0], v[0][1].price) for n, v in found.values.items()},
                         {rec.STOP: (rec.SCREENSHOT, 4094.0), rec.TARGET: (rec.ORDERS, 4110.0)})

    def test_what_fails_the_check_does_not_stop_it(self):
        found, asked = self.recover(reading([4105.0], [4110.0], method=rec.ORDERS), reading([4095.0]))
        self.assertEqual(asked, [rec.ORDERS, rec.SCREENSHOT])
        self.assertEqual(found.values[rec.STOP][0][1].price, 4095.0)
        self.assertIn("wrong side", found.why[rec.STOP][0])

    def test_a_value_the_trade_has_already_is_not_looked_for(self):
        found, asked = self.recover(reading((), [4110.0], method=rec.ORDERS), reading([4094.0]), have=[rec.STOP])
        self.assertEqual((asked, set(found.values)), ([rec.ORDERS], {rec.TARGET}))

    def test_what_is_still_unresolved(self):
        waits = rec.Suggestion(rec.STOP, 4095.0)
        self.assertEqual(set(rec.unresolved(None, None)), {rec.STOP, rec.TARGET})
        self.assertEqual(set(rec.unresolved(None, None, [waits])), {rec.TARGET})
        self.assertEqual(set(rec.unresolved(None, 4110.0, [rec.Suggestion(rec.STOP, 4095.0, answer=rec.DISMISSED)])),
                         {rec.STOP})
        self.assertEqual(rec.unresolved(4095.0, 4110.0), {})
        half = tracking.Track(targets=(tracking.Target(4110.0, 1.0, 0.0),))
        self.assertEqual(rec.unresolved(4095.0, 4110.0, track=half, contracts=2.0),
                         {rec.MORE: "Targets cover 1 of 2 contracts"})
        # One deleted while the trade was on covered nothing in the end.
        deleted = tracking.Track(targets=(tracking.Target(4105.0, 2.0, 0.0, dropped=True), *half.targets))
        self.assertEqual(rec.unresolved(4095.0, 4110.0, track=deleted, contracts=2.0),
                         {rec.MORE: "Targets cover 1 of 2 contracts"})
        more = rec.Suggestion(rec.MORE, 4120.0, 1.0)
        self.assertEqual(rec.unresolved(4095.0, 4110.0, [more], half, 2.0), {})

    def test_a_target_made_smaller_when_some_was_closed_another_way_says_nothing(self):
        def left(*exits, filled=1.0) -> float:
            """3 contracts; the order with the number "t" is a take profit, for 1 contract at last."""
            closed = tuple(tracking.Exit(str(n), 4105.0, qty, AT, None, order_id=order, how=how)
                           for n, (order, qty, how) in enumerate(exits))
            target = tracking.Target(4110.0, 1.0, filled, "t")
            return rec.uncovered(tracking.Track(targets=(target,), exits=closed), 3.0)
        self.assertEqual(left(("m", 2, "hand"), ("t", 1, "target")), 0)   # it can have been for all 3
        self.assertEqual(left(("m", 2, "hand"), ("s", 1, "stop"), filled=0.0), 0)
        self.assertEqual(left(("m", 1, "hand"), filled=0.0), 0)                   # 2 still open
        self.assertEqual(left(("t", 1, "target"), ("m", 2, "hand")), 2)   # nothing had closed before it was hit
        self.assertEqual(left(("s", 3, "stop"), filled=0.0), 2)

    def test_the_take_profits_you_added_count(self):
        half = tracking.Track(targets=(tracking.Target(4110.0, 1.0, 0.0),))
        more = rec.Suggestion(rec.MORE, 4120.0, 1.0)
        for answer, left in ((rec.CONFIRMED, set()), (rec.DISMISSED, {rec.MORE})):
            added = rec.with_more(half, [rec.replace(more, answer=answer)])
            self.assertEqual(set(rec.unresolved(4095.0, 4110.0, track=added, contracts=2.0)), left)


class ReaderErrors(unittest.TestCase):
    def test_tesseract_missing_is_said_plainly(self):
        """recovery checks for the readers' code by its text (it doesn't import them, to stay free of Qt)."""
        said = rec.screenshot_reading({}, {}, price_reader.TESSERACT_MISSING).why
        self.assertEqual(said, {rec.STOP: "the screenshot wasn’t read: Tesseract isn’t installed",
                                rec.TARGET: "the screenshot wasn’t read: Tesseract isn’t installed"})


# ---- the screenshot reader (the real Tesseract, on this PC) --------------------------------------------------------

@unittest.skipUnless(price_reader.find_tesseract(), "Tesseract isn't installed")
class ReadOnThisPC(unittest.TestCase):
    def read(self, **labels) -> rec.Reading:
        r = price_reader.read_prices(picture(**labels))
        return rec.screenshot_reading(r.values, r.unreadable, r.error)

    def test_reads_the_labels_and_they_pass(self):
        read = self.read(stop="4,095.0", entry="4,100.0", target="4,110.0")
        self.assertEqual([(v.field, v.price) for v in read.values],
                         [(rec.ENTRY, 4100.0), (rec.STOP, 4095.0), (rec.TARGET, 4110.0)])
        self.assertEqual(len(rec.cross_check(LONG, read)[0]), 3)

    def test_labels_of_something_else_are_read_and_thrown_out(self):
        for labels in (dict(stop="4,105.0"), dict(stop="4,095.03"), dict(stop="1,095.0"),
                       dict(stop="4,195.0", entry="4,200.0", target="4,210.0")):
            with self.subTest(labels):
                read = self.read(**labels)
                self.assertTrue(read.values)
                self.assertEqual(rec.cross_check(LONG, read)[0], [])


# ---- the screenshot import ------------------------------------------------------------------------------------------------------

class Case(dialogs.DialogCase):
    def bring(self, orders, shot=None, taken="16:00:00", apply=True, **more) -> FillReviewDialog:
        """A screenshot arrives with a chart picture whose labels read as `shot`, and Apply is pressed."""
        sent = payload(orders, taken) | {"chartTitle": "MGC1! 4,108.0"} | more
        buffer = QBuffer()
        picture().save(buffer, "PNG")
        sent["screenshot"] = "data:image/png;base64," + base64.b64encode(bytes(buffer.data())).decode()
        self.db.add_sightings(fs.sightings_of(fs.parse_payload(sent), fs.known_positions(self.db)))
        with mock.patch.object(fill_review_view.price_reader, "read_prices", return_value=shot or result()) as reader:
            dialog = FillReviewDialog(self.db, sent)
        self.read = reader.call_count
        self.addCleanup(dialog.deleteLater)
        if apply:
            dialog._apply()
        return dialog

    def only(self) -> Trade:
        (t,) = self.db.trades(open_too=True)
        return t

    def editor(self, trade: Trade) -> journal_view.TradeEditor:
        ed = journal_view.TradeEditor(self.db)
        self.addCleanup(ed.deleteLater)
        ed.load(trade)
        return ed

    def save(self, ed) -> bool:
        """Presses Save, with a strategy."""
        ed.strategy.pick("Pullback")
        return ed.save()

    def paste(self, ed, shot):
        with mock.patch.object(journal_view.price_reader, "read_prices", return_value=shot), \
                mock.patch.object(journal_view.price_reader, "find_tesseract", return_value="made up"), \
                mock.patch.object(ed, "read_times"):
            ed.add_pasted_image(picture())

    def suggested(self, ed) -> dict:
        return {name: [s.price for s in box.suggestions] for name, box in ed.suggestions.items() if box.suggestions}


class FromThePanel(Case):
    STOP, TARGET = o(3, SELL, "Stop Loss", 2, 4095, "09:30:00", CANCELLED), \
        o(2, SELL, "Take Profit", 2, 4110, "09:30:00", CANCELLED)

    def test_a_missing_stop_and_target_are_found_on_the_next_screenshot(self):
        self.bring([BUY_2, OUT_2])                               # the Filled view: no cancelled orders listed
        t = self.only()
        self.assertEqual((t.stop_price, t.target_price, t.risk_amount), (None, None, None))
        self.bring([BUY_2, self.TARGET, self.STOP, OUT_2])       # the All view
        t = self.only()
        self.assertEqual((t.stop_price, t.target_price, t.risk_amount), (4095.0, 4110.0, 100.0))
        ed = self.editor(t)
        self.assertEqual([ed.price_sources[n].text() for n in (rec.STOP, rec.TARGET)], ["From your orders"] * 2)

    def test_the_picture_is_not_read_when_the_orders_have_it_all(self):
        self.bring([BUY_2, self.TARGET, self.STOP, OUT_2], result([4000.0]))
        self.assertEqual((self.read, self.only().stop_price), (0, 4095.0))

    def test_an_order_price_that_cannot_be_right_is_left_blank_with_the_reason(self):
        self.bring([BUY_2, self.TARGET, self.STOP[:4] + (4095.03,) + self.STOP[5:], OUT_2])
        self.assertIsNone(self.only().stop_price)
        self.assertIn("4095.03 isn’t a price this contract can have", dialogs.BOXES[-1][2])

    def test_an_order_label_that_is_text_on_the_chart(self):
        labels = fs.order_labels({"orderLabels": ["SL 4,095.0", "Volume 4,095.0", "TP 4,110.0", "Buy 4,100.0"]})
        self.assertEqual([(v.field, v.price) for v in labels.values], [(rec.STOP, 4095.0), (rec.TARGET, 4110.0)])
        self.assertEqual(fs.order_labels({}).values, ())
        entry = [BUY_2, o(2, SELL, "Take Profit", 2, 4110, "09:00:00", WORKING)]       # shows that it is open
        self.bring(entry, result([4090.0]), "09:10:00", orderLabels=["SL 4,095.0"])
        t = self.only()
        self.assertEqual((self.read, t.stop_price, t.target_price, t.risk_amount), (0, 4095.0, 4110.0, 100.0))
        self.assertEqual(self.editor(t).price_sources[rec.STOP].text(), "From the order labels on the chart")


    def test_a_stop_for_every_entry_after_one_was_sold(self):
        rows = []
        for n, price, at in ((1, 4100, "09:00:00"), (4, 4102, "09:05:00"), (9, 4103, "09:15:00")):
            rows += [o(LONG_ID + n, BUY, "Market", 1, price, at),
                     o(LONG_ID + n + 2, SELL, "Stop Loss", 1, 4090, "09:30:00", CANCELLED)]
        self.bring(rows + [o(LONG_ID + 7, SELL, "Limit", 1, 4110, "09:10:00"),
                          o(LONG_ID + 12, SELL, "Market", 2, 4108, "09:30:00")])
        self.assertEqual(self.only().stop_price, 4090.0)


class FromThePicture(Case):
    def test_suggested_never_ticked_never_saved(self):
        dialog = self.bring([BUY_2, OUT_2], result([4095.0], [4100.0], [4110.0]), apply=False)
        (card,) = dialog.cards
        self.assertFalse({"stop_price", "target_price", "risk_amount"} & set(card.boxes))
        self.assertFalse([b.text() for b in card.findChildren(QCheckBox) if "4095" in b.text() or "4110" in b.text()])
        said = " ".join(label.text() for label in card.findChildren(QLabel))
        self.assertIn("Stop loss 4095: from screenshot, confirm", said)
        dialog._apply()
        t = self.only()
        self.assertEqual((t.stop_price, t.target_price, t.risk_amount), (None, None, None))
        self.assertEqual(self.suggested(self.editor(t)), {rec.STOP: [4095.0], rec.TARGET: [4110.0]})

    def test_what_fails_the_check_is_not_suggested_and_the_reason_is_said(self):
        self.bring([BUY_2, OUT_2], result([4105.0], [4100.0], [4110.0]))
        t = self.only()
        ed = self.editor(t)
        self.assertEqual(self.suggested(ed), {rec.TARGET: [4110.0]})
        self.assertIn("4105 is on the wrong side of the entry 4100", dialogs.BOXES[-1][2])
        self.assertFalse(ed.stop_flag.isHidden())         # empty, and flagged for you

    def test_nothing_found_stays_empty_and_flagged(self):
        self.bring([BUY_2, OUT_2], result())
        ed = self.editor(self.only())
        self.assertEqual((ed.stop.text(), self.suggested(ed)), ("", {}))
        self.assertFalse(ed.stop_flag.isHidden() or ed.target_flag.isHidden())

    def test_not_asked_again_once_dismissed(self):
        shot = result([4095.0], [4100.0], [4110.0])
        self.bring([BUY_2, OUT_2], shot)
        ed = self.editor(self.only())
        for name in (rec.STOP, rec.TARGET):
            ed._answer("Dismiss", ed.suggestions[name].suggestions[0])
        self.assertEqual(self.suggested(ed), {})
        self.assertFalse(ed.stop_flag.isHidden())
        self.assertTrue(self.save(ed))
        dialog = self.bring([BUY_2, OUT_2], shot)
        self.assertEqual(dialog.cards, [])
        self.assertEqual(self.suggested(self.editor(self.only())), {})

    def test_an_old_trade_you_typed_keeps_what_you_typed(self):
        self.bring([BUY_2, OUT_2])
        t = self.only()
        t.stop_price = 4092.0
        self.db.save_trade(t)
        self.bring([BUY_2, OUT_2], result([4095.0], [4100.0], [4110.0]))
        ed = self.editor(self.only())
        self.assertEqual((ed.stop.text(), self.suggested(ed)), ("4092", {rec.TARGET: [4110.0]}))

    def test_the_place_a_stop_was_moved_to_is_not_suggested_as_the_first(self):
        moved = [BUY_2, o(3, SELL, "Stop", 2, 4095, "09:05:00", CANCELLED), o(4, SELL, "Stop", 2, 4098, "09:30:00",
                                                                              CANCELLED), OUT_2]
        self.bring(moved, result([4098.0]))
        self.assertEqual(self.suggested(self.editor(self.only())), {})

    def test_a_stop_known_not_to_be_the_first_is_still_known_when_it_is_no_longer_listed(self):
        ended = o(4, SELL, "Stop Loss", 2, 4098, "09:20:00", CANCELLED)
        out = o(5, SELL, "Market", 2, 4096, "09:30:00")                         # past the stop
        shot = result([4098.0], [4100.0])
        self.bring([BUY_2, FromThePanel.TARGET, ended, out], shot)
        self.bring([BUY_2, out], shot)                                           # the Filled view
        ed = self.editor(self.only())
        self.assertEqual(self.suggested(ed), {})
        self.paste(ed, shot)
        self.assertEqual(self.suggested(ed), {})
        self.assertIn("4098 is where the moved stop ended", ed.read_info.text())

    def test_where_the_stop_is_dragged_to_while_open_is_not_suggested_beside_the_first(self):
        rows = [BUY_2, o(2, SELL, "Take Profit", 2, 4110, "09:00:00", WORKING)]
        self.bring(rows, result([4095.0], [4100.0]), "09:10:00")
        self.bring(rows, result([4098.0], [4100.0]), "09:20:00")
        self.assertEqual(self.suggested(self.editor(self.only())), {rec.STOP: [4095.0]})

    def typed_with_a_picture(self) -> int:
        image = journal_view.SHOTS_DIR / "made-up.png"
        picture().save(str(image))
        self.addCleanup(image.unlink, True)
        return self.db.save_trade(Trade(
            trade_date=DAY, trade_time="09:00", exit_time="09:30", symbol="Micro Gold (COMEX)", entry_price=4100.0,
            contracts=2.0, amount=160.0, images=[TradeImage("made-up.png", "5m")]))

    def test_the_picture_a_price_was_read_from_is_kept_with_it(self):
        self.typed_with_a_picture()
        shot = result([4095.0], [4100.0], [4110.0])
        (card,) = self.bring([BUY_2, OUT_2], shot).cards
        self.assertTrue(card.boxes[fs.SCREENSHOT].isChecked())
        t = self.only()
        self.assertEqual(len(t.images), 2)
        self.assertEqual({s.pictures for s in self.db.readings(t.id)}, {(t.images[1].filename,)})
        self.assertEqual(self.bring([BUY_2, OUT_2], shot).cards, [])                  # asked already: nothing new

    def test_no_picture_no_suggestion(self):
        self.typed_with_a_picture()
        dialog = self.bring([BUY_2, OUT_2], result([4095.0], [4100.0], [4110.0]), apply=False)
        dialog.cards[0].boxes[fs.SCREENSHOT].setChecked(False)
        dialog._apply()
        t = self.only()
        self.assertEqual((len(t.images), self.db.readings(t.id)), (1, []))
        self.assertIn("Stop loss left blank", dialogs.BOXES[-1][2])
        self.assertIn(rec.STOP, dialog.blank_prices[t.id])


# ---- on the trade ------------------------------------------------------------------------------------------------------

class OnTheTrade(Case):
    def setUp(self):
        super().setUp()
        self.bring([BUY_2, OUT_2], result([4095.0], [4100.0], [4110.0]))
        self.trade = self.only()
        self.ed = self.editor(self.trade)

    def press(self, what, name, n=0):
        self.ed._answer(what, self.ed.suggestions[name].suggestions[n])

    def answers(self) -> dict:
        return {s.field: s.answer for s in self.db.readings(self.trade.id)}

    def test_accepting_works_out_the_risk_and_r_and_is_kept_as_confirmed(self):
        self.press("Accept", rec.STOP)
        self.assertEqual((self.ed.stop.text(), self.ed.risk.text()), ("4095", "100"))   # 5 points x 2 x $10
        self.assertIsNone(self.only().stop_price)                                       # not before Save
        self.assertEqual(self.answers()[rec.STOP], rec.PENDING)
        self.assertTrue(self.save(self.ed))
        t = self.only()
        self.assertEqual((t.stop_price, t.risk_amount, t.r_multiple), (4095.0, 100.0, 1.6))      # $160 made
        self.assertEqual(self.answers(), {rec.STOP: "screenshot (confirmed)", rec.TARGET: ""})
        self.assertEqual(self.ed.price_sources[rec.STOP].text(), "Screenshot (confirmed)")
        self.assertEqual(self.suggested(self.ed), {rec.TARGET: [4110.0]})                # the other one still waits

    def test_the_box_no_longer_asks_for_it_once_accepted(self):
        self.ed._flag_time(self.ed.stop, "made up")
        self.assertTrue(self.ed.stop.property("unread"))
        self.press("Accept", rec.STOP)
        self.assertEqual((self.ed.stop.property("unread"), self.ed.stop.toolTip()), (False, ""))

    def test_edited_it_is_your_own_value(self):
        self.press("Edit", rec.STOP)
        self.ed.stop.setText("4094")
        self.assertEqual(self.ed.risk.text(), "120")                                     # follows the stop
        self.assertTrue(self.save(self.ed))
        self.assertEqual((self.only().stop_price, self.answers()[rec.STOP]), (4094.0, rec.YOURS))
        self.assertEqual(self.ed.price_sources[rec.STOP].text(), "Yours")

    def test_a_risk_you_typed_stays(self):
        self.ed.risk.setText("90")
        self.press("Accept", rec.STOP)
        self.assertEqual(self.ed.risk.text(), "90")

    def test_the_risk_goes_on_following_the_stop_once_saved(self):
        self.press("Accept", rec.STOP)
        self.assertTrue(self.save(self.ed))
        self.assertEqual(self.db.read_open(), [])            # it is still no trade that the screenshot import made while open
        self.ed.stop.setText("4090")
        self.assertTrue(self.save(self.ed))
        self.assertEqual(self.only().risk_amount, 200.0)
        self.ed.stop.setText("")
        self.assertTrue(self.save(self.ed))
        self.assertEqual((self.only().stop_price, self.only().risk_amount), (None, None))

    def test_a_risk_you_changed_afterwards_is_yours(self):
        self.press("Accept", rec.STOP)
        self.assertTrue(self.save(self.ed))
        self.ed.risk.setText("90")
        self.assertTrue(self.save(self.ed))
        self.ed.stop.setText("4090")
        self.assertEqual(self.ed.risk.text(), "90")

    def test_read_again_it_is_asked_again_and_stays_until_answered(self):
        self.press("Dismiss", rec.STOP)
        self.press("Accept", rec.TARGET)
        self.assertTrue(self.save(self.ed))
        self.ed.target.setText("")
        self.assertTrue(self.save(self.ed))
        self.assertEqual(self.suggested(self.ed), {})
        self.paste(self.ed, result([4095.0], [4100.0], [4110.0]))
        self.assertTrue(self.save(self.ed))
        self.assertEqual(self.suggested(self.ed), {rec.STOP: [4095.0], rec.TARGET: [4110.0]})

    def test_tab_goes_from_the_box_to_its_buttons(self):
        box = self.ed.suggestions[rec.STOP]
        at, names = self.ed.stop, []
        for _ in box.findChildren(QPushButton):
            at = at.nextInFocusChain()
            names.append((box.isAncestorOf(at), at.text()))
        self.assertEqual(names, [(True, "Accept"), (True, "Edit"), (True, "Dismiss")])

    def test_not_saved_it_is_asked_again(self):
        self.press("Accept", rec.STOP)
        self.press("Dismiss", rec.TARGET)
        self.ed.load(self.db.trade(self.trade.id))
        self.assertEqual(self.suggested(self.ed), {rec.STOP: [4095.0], rec.TARGET: [4110.0]})


class AcceptedWhileOpen(Case):
    def test_the_risk_follows_when_contracts_are_added(self):
        target = o(2, SELL, "Take Profit", 2, 4110, "09:00:00", WORKING)
        self.bring([BUY_2, target], result([4095.0], [4100.0]), "09:10:00")
        ed = self.editor(self.only())
        ed._answer("Accept", ed.suggestions[rec.STOP].suggestions[0])
        self.assertTrue(ed.save())
        t = self.only()
        self.assertEqual((t.is_open, t.stop_price, t.risk_amount), (True, 4095.0, 100.0))
        self.bring([BUY_2, o(6, BUY, "Market", 1, 4103, "09:15:00"), target], taken="09:20:00")
        t = self.only()
        self.assertEqual((t.entry_price, t.contracts, t.stop_price, t.risk_amount), (4101.0, 3.0, 4095.0, 180.0))


class PastedPicture(Case):
    def test_suggested_beside_the_boxes_and_kept_until_answered(self):
        ed = self.editor(Trade(trade_date=DAY, symbol="Micro Gold (COMEX)"))
        self.paste(ed, result([4095.0], [4100.0], [4110.0]))
        self.assertEqual([box.text() for box in ed._price_boxes().values()], ["", "", ""])
        self.assertEqual(self.suggested(ed), {rec.ENTRY: [4100.0], rec.STOP: [4095.0], rec.TARGET: [4110.0]})
        ed._answer("Accept", ed.suggestions[rec.STOP].suggestions[0])
        ed._set_outcome("breakeven")
        self.assertTrue(self.save(ed))
        t = self.only()
        self.assertEqual((t.entry_price, t.stop_price, t.target_price), (None, 4095.0, None))
        self.assertEqual(self.suggested(self.editor(t)), {rec.ENTRY: [4100.0], rec.TARGET: [4110.0]})

    def new_trade(self, symbol="") -> journal_view.TradeEditor:
        ed = self.editor(Trade(trade_date=DAY, symbol=symbol))
        ed.contracts.setText("2")
        return ed

    def test_the_risk_follows_the_symbol(self):
        for first, risk in (("", ""), ("Micro E-mini NASDAQ (MNQ)", "20")):      # 5 points x 2 x $2
            with self.subTest(first):
                ed = self.new_trade(first)
                self.paste(ed, result([4095.0], [4100.0], [4110.0]))
                for name in (rec.ENTRY, rec.STOP):
                    ed._answer("Accept", ed.suggestions[name].suggestions[0])
                self.assertEqual(ed.risk.text(), risk)
                ed.symbol.set_value("Micro Gold (COMEX)")
                ed.symbol.changed.emit()                                          # as a click on it does
                self.assertEqual(ed.risk.text(), "100")

    def test_a_removed_picture_takes_its_suggestions_along(self):
        ed = self.new_trade("Micro Gold (COMEX)")
        self.paste(ed, result([4195.0], [4200.0], [4210.0]))                      # the wrong chart
        ed.remove_screenshot()
        self.assertEqual((self.suggested(ed), ed.read_info.text()), ({}, ""))
        self.paste(ed, result([4095.0], [4100.0], [4110.0]))
        self.paste(ed, result([4095.0], [4100.0], [4112.0]))
        ed._answer("Accept", ed.suggestions[rec.ENTRY].suggestions[0])
        ed._set_outcome("breakeven")
        self.assertTrue(self.save(ed))                                            # (known after a restart too)
        ed = self.editor(self.only())
        ed.remove_screenshot()
        self.assertEqual(self.suggested(ed), {rec.STOP: [4095.0], rec.TARGET: [4112.0]})
        self.assertTrue(self.save(ed))
        self.assertEqual([s.price for s in self.db.readings(self.only().id)], [4095.0, 4100.0, 4112.0])
        self.assertEqual(ed.price_sources[rec.ENTRY].text(), "Screenshot (confirmed)")

    def test_a_picture_without_labels_is_said_once(self):
        ed = self.new_trade("Micro Gold (COMEX)")
        nothing = result()
        nothing.error = "No price labels found."
        self.paste(ed, nothing)
        self.assertEqual(ed.read_info.text(), "Nothing was read from the screenshot: no price labels found")

    def test_several_labels_of_a_colour_are_all_offered(self):
        ed = self.editor(Trade(trade_date=DAY, symbol="Micro Gold (COMEX)"))
        self.paste(ed, result([4095.0, 4094.0], [4100.0], [4110.0]))
        self.assertEqual(self.suggested(ed)[rec.STOP], [4095.0, 4094.0])
        ed._answer("Accept", ed.suggestions[rec.STOP].suggestions[1])
        self.assertEqual(ed.stop.text(), "4094")
        self.assertNotIn(rec.STOP, self.suggested(ed))


if __name__ == "__main__":
    unittest.main()
