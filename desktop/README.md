# Afterbell Journal for Windows

A trading journal for Windows (Python + PySide6 + SQLite). Everything is stored on your PC.

## Running it

1. Install Python 3.10+ from python.org (tick **Add python.exe to PATH**).
2. Double-click **Afterbell Journal.bat**. The first launch installs PySide6 into a private `.venv` folder; after that it opens straight away.

## Installed app

People who just want to use it install a package that brings its own Python. How that is made, and what Windows says about it, is in [PACKAGING.md](PACKAGING.md).

## Where your data lives

`%APPDATA%\AfterbellJournal\` — `journal.db` (SQLite) and `screenshots\`. Use **File → Open data folder** to get there. Every trade is written to disk the moment you press Save (the review flag saves the moment you click it), so nothing is lost when you close or restart. Opening the app a second time shows the window that is open already (`one_window.py`): two would save over each other's changes. If you close with unsaved edits, the app asks first. The first time you open the app each day it also keeps a dated copy in `backups\` (the last 14). **File → Export trades to CSV…** gives you a spreadsheet copy.

## Backups

- **File → Save a backup…** puts your whole journal in one `.afterbellbackup` file: trades, missed reads, screenshots and settings. Keep a copy somewhere else than on this PC.
- **File → Restore a backup…** checks the file, saves a backup of the journal you have now in `backups\`, and puts the other one in its place while the app restarts. If that is interrupted, the next start finishes it. A new journal's first window has it too.
- The file is a plain zip (`backup.py`), so its `journal.db` and `screenshots\` can always be taken out by hand.

## When something goes wrong

Errors, crashes and what each import did are written to `afterbell-journal.log` in the data folder (`app_log.py`). It stays on your PC. **Help → Save a report for the developer…** shows, and then saves, a short text without any trades, notes, prices or names, for you to send yourself.

## Tabs

- **Journal**: year tabs, month tabs (with trade counts) and that month's entries. Click an entry to edit it, or **+ New trade** (Ctrl+N). Ctrl+S saves. Ctrl+V pastes a screenshot from the clipboard (Win+Shift+S → Ctrl+V works well), or you can drag an image file onto the screenshot box.
  - **Account** (pick one): one to start with, to rename or add to: **+** or **Accounts → Manage accounts…** to add any account with or without a size. Your last choice sticks: new trades start on it until you pick another.
  - **Outcome** (optional): Hit Take Profit / Hit Stop Loss / Closed Manually (shows *Exit price*) / Break-even. The P/L is worked out from risk, entry, stop loss, take profit and RR — TP = risk × RR, SL = −risk, manual = risk × (exit − entry) ÷ (entry − stop) for longs and shorts, BE = 0 — shown in dollars and R, and Win / Loss / Breakeven is set for you. Tick **Override** by the amount to type the P/L yourself (marked in amber, and ✎ in lists). With no outcome picked it works as before.
  - **Screenshots**: as many as you like per trade, each labelled with a timeframe (quick-pick buttons or *Other*). Add with *Add image…*, *Paste* / Ctrl+V or drag-and-drop. Edit the labels with *Edit labels…* or **Tags → Manage timeframes…**.
  - **Read prices from a screenshot** (offline): pasting or uploading a TradingView screenshot reads the coloured labels on its right-hand price axis — red = stop loss, grey = entry, green = take profit (blue, black and other colours are ignored) — and suggests them under the boxes that are empty: “4095 from screenshot, confirm”, with **Accept**, **Edit** and **Dismiss**. Nothing is filled in until you choose (and kept once you press Save), and the suggestion waits with the trade until you do. Removing the screenshot removes what only it showed. **Read prices & times** runs it on the selected screenshot. A price that can't be right (too far from the entry, on its wrong side, not on the contract's tick) isn't suggested, and the reason is shown. The line under a box says where its value came from. Accepting a stop loss works out an empty risk, which follows the symbol, entry, stop and contracts until you type one. Needs the free Tesseract OCR: `winget install UB-Mannheim.TesseractOCR`.
  - **Read entry / exit times from a screenshot** (offline, `time_reader.py`): finds TradingView's trade arrows (blue ↑ buy, red ↓ sell; the last arrow is the exit, the one before it on the other side the entry) and reads the time the **Candle Times** indicator prints under each arrow's candle. These are candle open times, in the indicator's timezone (keep it on your journal's time zone). When the chart's bottom time axis can be read, it double-checks the minutes. A time is only filled when it reads clearly; otherwise the box is left blank with an amber outline and the reason underneath. On paste it only fills empty times (a new trade's starting "now" time counts as empty); **Read prices & times** fills both. Trades with fills from an Orders screenshot or a CSV file keep those exact times. For best results zoom in so the label under each arrow stands alone, and set Candle Times' text colour to white: faint grey labels are only accepted when the time axis confirms them.
  - **Partials**: tick *Took partials* to log each partial exit (price, contracts, P/L) plus the runner's final exit (Hit Take Profit / Stop Loss / Closed Manually / Break-even). Leave a P/L blank and it's worked out as risk × share of the position × (exit − entry) ÷ (entry − stop) — needs every exit's contracts plus Risk, Entry and Stop loss — or type it. The trade's P/L and R are the total of every exit. The screenshot review and the CSV imports fill the partials in from the exits that really happened, with how each one ended, when they add up to the trade exactly; otherwise they stay empty and the reason is shown. A trade closed in one go gets its **Outcome** instead. What you typed is never replaced. For trades already in your journal, **Fill in from fills** does the same. A trade that is still open gets the partials taken so far, and the next screenshot adds the rest. Under each exit stand its time, its R and what closed it, with **Screenshot** until you change it.
  - **Reduced risk** (Yes = a valid setup taken at smaller size) and **Rules followed** (Yes / No / blank).
  - **Your own questions**: **Tags → Manage questions…** adds questions asked on every trade, answered with Yes / No, a rating from 1 to 5 or one answer from your list. Answering is always optional. Renaming a question or an answer keeps what you answered; an archived question is no longer asked, and past trades keep their answers.
  - **View on chart** (top of the trade, and on each Review › Gallery card): opens the trade's symbol and timeframe (the selected screenshot's label, else the first one with a label, else 15m) in TradingView, in your default browser. The link (`chart_link.py`) holds nothing else about the trade. Greyed out until the trade has a symbol.
  - **Contract** (next to Symbol): for futures, View on chart opens the exact contract the trade was taken on (e.g. `COMEX_MINI:MGCZ2026`) instead of the continuous chart (`MGC1!`), whose older prices shift by $20–30 after every roll. It's filled in from the trade's fills (the entry fill), else worked out from the date: gold (MGC/GC) G J M Q V Z, moving to the next contract 2 business days before first notice day; Nasdaq (MNQ/NQ) H M U Z, moving 8 days before the third-Friday expiry. The note under the box says which. Type over it to change it (`MGCZ6` or `MGCZ2026`); clear it to have it worked out again. A futures trade it can't work out opens the continuous chart, marked "continuous chart, prices may be shifted". Exchange prefixes are `TV_FUTURES_EXCHANGES` and the roll settings are next to it in `config.py`; the logic is in `contracts.py`. A trade saved without one gets it worked out and saved the first time it's needed.
  - **Setup quality**: half stars — click the left half of a star for .5, the right half for a whole star, and the same one again to take the rating off. A new trade isn't rated until you rate it.
  - **Risk ($)**: type what you risked; **Risk % of account** is worked out from that trade's account size (read-only).
  - **Strategy** (optional): your own list, kept in **Tags → Manage strategies and checklists…** (or **+** on the trade), or Other with a name of its own.
  - **Checklist**: each strategy can have its own questions. **Open checklist** shows them in a floating window that stays on top of other windows, so you can leave it open beside TradingView while you plan the trade (untick *Stay on top* if you'd rather it didn't). Click an answer again to clear it. Answers are saved when you press Save trade; a saved trade shows them in place, with **Edit answers** to correct one.
  - **Symbol**: quick-pick buttons, **+** to add one to the list, or Other to type any symbol.
  - **Entry → exit** times, 12-hour, in your journal's time zone — type "9:30 am", "930pm" or "9pm" (24-hour like "21:30" works too). Entry starts at the current time on a new trade — change it to when you actually took the trade. The entry time puts the trade in one session (Sydney, Asian, London or New York); the label shows the session and how long the trade ran.
  - **Flag for review**: the button by Delete marks a trade "Needs review — come back later". It saves immediately. Find flagged trades with *Needs review only* on the Review tab, and clear the flag with *Mark as reviewed*.
  - **Risk : reward**: fill in entry, stop loss and take profit and the RR is worked out (long or short), or tick *Type manually*.
- **Review › Calendar**: a month grid. Each day shows its net P&L and number of trades, tinted green for a profit day and red for a loss day. Click a day (or its ▾) to drop down that day's trades; click a trade to open its full review. ‹ › change month, **Today** jumps back.
- **Review › Gallery**: a gallery of every screenshot with its result, strategy, tags, "Other" reason and review notes underneath. Filter by win/loss, strategy, symbol, tag and year. Click an image for full size. **Isolate** (the button beside the Gallery heading) shows a few trades on their own: click it, click the trades you want (each gets a tick; a bar shows how many are selected), then **Go** to see only those, under an "Isolated (n)" label. **Exit** returns to the full gallery exactly where you were scrolled to, with the same filters, and clears the selection. It only changes what is shown: nothing is saved or changed. A selected trade stays included even if a filter you change afterwards hides it, and opening a trade from the isolated view and coming back to Review returns to the isolated view.
- **Review › Missed Reads**: setups you read but didn't take — date/time, instrument, direction, strategy, screenshots, planned entry/stop/target, notes, and the outcome (Hit TP / Hit SL / Neither) once you know. Shows the hypothetical R (TP = planned RR, SL = −1R, Neither = 0R) and the tab's own count, hypothetical win rate and average R. Stored separately and never part of any trade stat.
- **Stats › Sharpe ratios**: all trades vs Rules followed = Yes, side by side — average per-trade R ÷ standard deviation of R (sample, n − 1, not annualised; trades without a risk amount left out). Next to them, **Partials**: how many trades had partials, what was banked through them, and the total with partials vs holding full size to the runner's exit. Plus the breakdown **Reduced vs full risk**.
- **Stats › Your questions** (there once you have one): pick a question to keep only the trades with the answers you choose. **Split charts and tables by it** splits the equity curve and every breakdown table by answer, and a table compares the answers for every strategy.
- **Stats › Review report** (top of the Stats tab): **Weekly Review** (Monday–Sunday), **Monthly Review** or **All Time**, with ‹ › to move between weeks/months and **Today** to jump back. Shows a summary (trades, win rate, net P&L, average R, profit factor, expectancy) against your all-time average with ▲/▼, mistakes ranked by the money lost on trades with them, the most frequent mistake, best strategy/symbol/session, low vs high setup-quality results, rules followed vs broken, and a one-line focus for next period. It follows the account and every filter on the page except the year. Under 5 trades it warns the results aren't meaningful yet.
- **Stats**: switch between **All accounts** and each account at the top — every number follows it. Includes return on account, average risk ($ and %), average R and max drawdown, plus a by-account table. Also win rate, average win vs loss, profit factor, expectancy, most common mistake and more, an equity curve, and breakdowns by strategy, symbol, session, time of day and tag (each with expectancy). Filter by strategy, symbol, session, time of day, minimum RR and any tags. Double-click a breakdown row to filter by it.

## Time zone

A new journal starts on this PC's time zone; the first-run window shows it, and **View → Time zone…** changes it while nothing is logged. After that it is fixed: every saved time means the time there, so a change would move your trades to another moment.

## Trades from Orders screenshots

**The trade review.** Paste a screenshot of TradingView's Orders panel into a trade, or press **Import → Orders screenshot…**: it is read on this PC (`orders_shot.py`, with the free Tesseract OCR program).
The journal groups them into positions, per exact contract (`MGCZ2026` and
`MGCG2027` are never mixed), and matches each to a trade by symbol and
time (`fill_review.py`). It then shows a review window (`fill_review_view.py`): clear matches fill in **empty** entry /
exit time, entry / exit price and **Contracts**. Unclear matches wait for you to pick the trade, and anything you
already typed is only replaced if you tick it. **Only your latest trade is set to "Create a new trade"** (as an open
trade while you are still in it; when one order closed a trade and opened the latest one the other way, both are).
Older positions that aren't in the journal are listed apart under their own heading, set to "Don't apply", and
become a trade only if you choose that on one yourself. A position is never offered as a new trade when its fills
can't be relied on, and its card says why: the Orders table is cut off (open Orders, choose All, scroll so the whole
trade is listed, take the screenshot again), the chart's time zone couldn't be read, a row of that contract couldn't be read, a time
has no date or year or is in the future, or a buy and a sell show the same time with nothing to say which came first.
What says it is the table's own order, where the table is sorted by time and doesn't just list one second by order
number (those are the order the orders were placed in, which only Market orders are sure to fill in), else that a
Take Profit / Stop Loss order can only close a trade. Every row that couldn't be used is listed at the top of the
window (tests: `tests\test_fill_review.py`, `tests\test_fill_review_db.py`, `tests\test_fill_review_dialog.py`).

**What the review refuses to do, and why.** It would rather stop with a message than save a wrong trade.

- A row with a reading that couldn't be checked is skipped and named; no new trade is created from its contract
  until you have looked (the screenshot window marks it for you to correct).
- It never drops what a cancelled (or still working) order had already filled.
- It creates no new trade from a table it can't vouch for. A trade you already have can still be filled in from
  those fills, because you see them and choose.
- It doesn't pick the Orders view for you: choose **All** yourself. If another view was showing, the review window
  tells you.

**A trade that is already in the journal is never made a second time.** Fills are recognised by their key and by
their order number, so a trade imported from Tradovate's Fills or Orders report (or read while an order was only
partly filled) shows as already in your journal, whatever time or symbol it was saved with. A position with no fills in
the journal is still checked against every trade on its day and the day either side: one in the same market with
the same size and an entry price within a tick comes up as "Looks like the trade of … already in your journal",
set to "Don't apply" with that trade to pick ("Create a new trade" stays in the list for when it really is another
one). A trade you typed in by hand with the date a day out (one taken after midnight and typed with the session's
date, say) holds your latest position back in the same way: it has no fills of its own, is in the same market, and
nothing it records (direction, contracts, entry price, time of day) says it is another trade. A trade that another
position of the same screenshot is already on is never offered to a second one. The check is made again at the moment a
new trade is saved.

**A trade that is still open is not a fault, and a cut-off table is not guessed at.** Import while you are in a trade
and the window is set to **Create as open** when a working stop or target shows that you are in it (otherwise it
asks). It is listed as "Open" in the Journal and left out of every stat, total and export. Import a new screenshot
after it closes, or import a CSV file with its exits, and that same trade is closed, with its result: never a second
one. What you typed, cleared or left unticked on it stays. You can also close it by hand, by filling in its result.
When the rows that tie the new fills to that trade have left the table (it may have closed, and these be the next
trade), the window asks instead of closing it: take the screenshot on the day it closes, with Orders on **All**. It also asks when
your working stop or target is for fewer contracts than the rows listed leave open. If a file of closed pairs was
imported while part of a trade was still open, the next screenshot goes on with that trade: it keeps the file's result until
the rest has closed, then gets the whole one. Choose **Create as open** there only if it really is another trade.
Where the fills alone can't tell a whole Orders table from one that starts part-way, your orders are asked:

- the open trade has a working order on its closing side (its stop or target), or an earlier trade was closed by a
  Take Profit / Stop Loss order: the closed trades before it are taken as whole (matched, or created if you choose);
  with neither, they say "may be incomplete", and that this clears once the open trade has closed;
- the fills end flat but an order of that contract is still working since that trade: it may be the stop of a trade
  that is open now, with its entry row missing. The position is offered, but not set to "Create a new trade";
- a position whose first fill is a Take Profit / Stop Loss order (they close trades, they don't open them) can't be
  made into a new trade;
- an exit whose entry row has left the table would read as a new trade the other way round. It isn't set to "Create a
  new trade" (nor is what follows it in that contract) when something speaks against it: a cancelled Take Profit / Stop
  Loss order on its own side from before it, or an earlier screenshot that showed a position open which it would close.

With no such evidence (the Orders tab on its Filled view, or market orders in and out with no stop), a table cut off
while a trade is open can still read as a closed trade: keep Orders on **All** and check the card before pressing
Apply.

**Orders, on the trade page.** A trade made from a screenshot or a CSV file shows what its orders and fills prove
(`orders_panel.py`): the first and last stop and when it was moved, each target, and each exit with its P/L and R. What
can't be proved is said, never guessed, and a stop, target or risk that is missing is flagged beside its box.

**Dates like 03/12/2026** are read by what the table itself shows (a number above 12 is the day; a fill can't be
in the future), then as day first (03/12 is 3 December) when that is also the more recent reading. If those leave
two possible days, no new trade is created from that date and the window says so. **One review at a time**: finish
the open review window before you import again.

**Stop loss and take profit** come from the Orders table first (open Orders → All so cancelled orders are listed): the
orders on the other side of the position, from 5 seconds before its entry to 2 minutes after its exit (never into the
next position). The table only shows each order's *last* price, so a single stop is offered with a note saying so; a
stop that was moved or placed again (several stop prices, or one at break-even or in profit), a trailing stop, or a
stop the trade was closed beyond without it filling is left **blank** with the reason, for you to type the original,
and risk and R stay blank with it. A stop that came with the entry (its bracket's Stop Loss, or an order numbered
straight after the entry's) is the original even when you replaced or split it later; two such stops are averaged by
size. Every review also remembers your stop and limit orders as they were, so a stop seen while the trade was open is
used as the original, and one that wasn't there yet isn't (two plain stops first seen side by side stay blank: one can
have been added later). Several take profits: the one nearest the entry is used and the others are named. One you
deleted while the trade was open only counts when there is no other, and then the last to go. The stops and targets a
trade had, when its stop was moved, and what each exit made (dollars and R) are kept with the trade, on this PC only
(`tracking.py`).

A screenshot pasted into a trade is kept with it as a chart image.
Only when your orders don't give a **take profit** or **stop loss** is it looked for further (`recovery.py`): in the
picture's green and red price labels, read by the same reader as pasted screenshots. Every value has to pass the same
check against the fills: the entry, the side, the distance, the tick and, where known, the contracts. A price from the picture is never filled in for you: it waits on the trade as “from
screenshot, confirm” until you accept, change or dismiss it, and the picture is kept with the trade to check it
against (unticked, the price isn't suggested). What isn't found stays blank and is flagged, for you to type in. **Risk** is filled in as |entry − stop| ÷ tick size × tick value × contracts,
from `CONTRACT_SPECS` in `config.py` (e.g. MGC $1 per 0.10, GC $10 per 0.10, MNQ $0.50 per 0.25, NQ $5 per 0.25),
which gives the trade its R multiple; a risk you typed is only replaced if you tick it, and no stop loss means no risk
(flagged). **Contracts** is the biggest position held and the risk is left to you when you scaled in and out or the
stop covered only part of the position, as for an imported trade. The exact fills, to the second, are kept with the
trade (`trade_fills` table) and listed under it in the editor. The exit price is now kept on every trade; the P/L
still uses it only for "Closed Manually".

## Importing trades from a CSV file

**Import** (the plain button beside **+ New trade** on the Journal tab, Ctrl+I, or **File → Import trades from CSV**) reads a broker's export file and turns it into trades. Pick the source, then the file (the file window always opens in Downloads):

- **Tradovate**: any of the Fills, Orders, Performance or Position History reports (Reports → pick the report and dates → **Download CSV**). The Fills report is the best one: it has every execution with its exact time in UTC. Import the file as it was downloaded; one that was opened and saved again in a spreadsheet loses its fill numbers and seconds (a re-saved Performance or Position History report is refused for that reason). To get stop losses and take profits too, pick the **Fills and Orders reports together** (hold Ctrl), or press **Add Orders file…** in the preview; see below.
- **DeepCharts**: Trading → Strategy Report → Generate Report → **Export CSV** (columns `Symbol;Quantity;Entry DT;Entry Price;Exit DT;Exit Price;ProfitLoss`).
- **Generic CSV**: any other file. You say which column is which (symbol, date / time, long or short, contracts, entry and exit price, and optionally P/L, account, stop loss and up to four take profits), and whether each row is a finished trade or a single buy or sell. The choice is remembered for the next file with the same columns. A Tradovate or DeepCharts file the journal doesn't recognise lands here too; nothing is guessed.

Before anything is saved you get a **preview**: one row per trade with date, time, symbol, long / short, contracts, entry, exit, P/L, stop loss, take profit, risk and R, each with a tick box (and **Select all**). Hover a cell to see where its value comes from, or why it is blank. **Import N trades** saves the ticked ones; **Cancel** saves nothing.

- **Partial fills are grouped** into one trade per account and contract, from flat to flat again: contracts is the biggest position held, entry and exit are the size-weighted averages, and a single fill that closes one position and opens the opposite one is split into two trades.
- **Duplicates** are flagged and unticked: *Already in your journal* (the very same fills were imported or read before, or a trade with the same market, minute, size and entry price exists) and *Looks like one you have* (a trade in the same market and account within 15 minutes at about the same price). Hover the flag to see which trade it means. Importing the same file twice therefore adds nothing.
- **Rows that couldn't be read** are listed at the bottom with the row number and the reason; a position **still open** at the end of the file is shown but can't be imported until it is closed. A trade that is still open in your journal (from a screenshot) is closed by the file instead of being imported again. A file of closed pairs (Performance, Position History, DeepCharts) can't show contracts you still hold, so there you tick the box yourself.
- **Times** are converted to your journal's time zone, and the preview says which zone the file's times were taken to be in: UTC for Tradovate's Fills report (the file says so); this PC's clock on the day of the download for Tradovate's other reports (that is how Tradovate writes them); your journal's time zone, as an assumption, for DeepCharts and Generic CSV files that don't state a zone. Change it in **Times in the file** if that's wrong: for DeepCharts it should match Settings → General → Time Zone in DeepCharts.
- The **exact contract** is kept (`MGCZ6` in the file is stored as `MGCZ2026`), so *View on chart* opens that contract. A file that only gives `MNQ` gets the contract worked out from the date, as for a trade typed by hand.
- The **P/L** is the file's own figure where it has one, otherwise it is worked out from the fills (before commissions and fees, like the screenshot review), using `CONTRACT_SPECS` in `config.py`. A contract not listed there gets $0 for you to type in.

### Stop loss and take profit

- **Where they come from**: Tradovate's Orders report, alone or together with the Fills report, or the Stop loss / Take profit columns you choose for a Generic CSV. Tradovate's Fills, Performance and Position History reports and DeepCharts' Strategy Report don't have them; the preview says so and the trades still import. The Orders report can't be combined with Performance or Position History.
- **With Fills and Orders together**, trades come only from the Fills report, so nothing is counted twice. If the two files don't belong together, the preview says why and reads no stops or targets.
- **Nothing is guessed.** The stop is left blank, with the reason, when it was moved to the entry or beyond, had several prices, was a trailing stop, or could belong to another trade. The report shows the price an order ended at: if you only tightened a stop, its first price may not be in the file.
- **Risk** is worked out from the entry, stop and contracts. It stays blank when that wouldn't be exact, for example when you scaled in and out or the stop covered only part of the position.
- **Several take profits**: the nearest to the entry is saved as the Take profit, and all of them are kept with the trade. The trade screen lists them under **Take profit** ("TP orders in the file: …") when they say more than the box does.
- **Trades already in your journal** can get their missing stop loss, take profit and risk from the Orders report: leave **Fill in what's missing on N trades already in your journal** ticked. Only blanks are filled, and only on trades whose order numbers match exactly. It also fills in their partials when they have none and no Outcome, and how the runner ended when that is blank. Trades whose P/L is worked out from an Outcome or from partials you typed, and a trade you are editing with unsaved changes, are left alone; the preview and the message at the end say which.

These readings were built from made-up Orders reports, not a real export, so check the first one you import against your own trades.

### After the import

Imported trades are saved the same way as any other trade, so stats, the calendar, and the gallery treat them like the rest. What the file doesn't say is left blank: strategy, notes, tags and screenshots, and any stop loss, take profit or risk that couldn't be read. They are tagged **Imported**, and trades with fills from an Orders screenshot are tagged **Screenshot** (Tags → Manage tags, category *Source*; rename them if you like). The journal sets these two tags itself, so they can't be switched off on a trade. Whenever some imported trades still lack a stop loss or risk a tick box **Imported, missing stop or risk (N)** appears above the Journal list: tick it to list them from every month and finish them one after another. A copy of the journal from just before each import is kept in `backups\before-import-….db` (the last 5).

Worth knowing: picking an **Outcome** on it works the P/L out by the usual formula, replacing the file's figure (tick **Override** to keep the file's); and the screenshot review recognises trades imported from Tradovate's Fills or Orders report by their order numbers, so a screenshot of a day you already imported that way shows them as already in your journal. Trades from other files hold no order numbers: those are offered for you to confirm.

The reading is in `trade_import.py`, grouping fills into trades in `positions.py` (the screenshot review uses the same one), matching orders to trades in `order_match.py`, the window in `import_view.py`. Tests: `.venv\Scripts\python.exe -m unittest discover -s tests` (sample files for every format are in `tests\samples` and `tests\samples_sltp`, written by `tests\make_samples.py`).

## Extending

- **Tags**: use **Tags → Manage tags…** (Ctrl+T) to add, rename or archive tags, put them in groups, or create new categories. Or edit `DEFAULT_TAGS` in `config.py`; new entries show up on the next launch. Tags in the `Mistakes` category (plus "Rules broken") feed the "Most common mistake" stat.
- **Symbols**: **Tags → Manage symbols…**, the **+** button on a trade, or `DEFAULT_SYMBOLS` in `config.py`.
- **Strategies and questions**: the Tags menu.
- **Session times**: `SESSION_OPENS` in `config.py`. Each session starts at its market's open in that market's own time — Sydney 9:00 am (Sydney), Asian 9:00 am (Tokyo), London 8:00 am (London), New York 9:30 am (New York) — converted to your journal's time zone for each trade's date, so daylight saving is handled. On Sydney time, mid-October that's Sydney 9:00 am, Asian 11:00 am, London 6:00 pm, New York 12:30 am.
- **Stats**: in `stats.py`, write a function `(trades, tags) -> StatResult` and add it to the `STATS` list. It appears as a new tile and follows the tag filter automatically.
- **Currency symbol**: `CURRENCY` in `config.py`.
