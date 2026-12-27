# Afterbell Journal

A free trading journal for Windows. Everything you write stays on your own PC: there is no account, no tracking, no AI and no
connection to a broker.

**Afterbell Journal is in beta.** Expect rough edges, check each trade before you save it, and make backups.

**Website and Windows download: https://afterbell-journal.vercel.app**

![A trade in the PC app](docs/journal.png)

*Every trade, price and order number in the pictures on this page is made up.*

**On this page**

1. [What is in this repository](#what-is-in-this-repository)
2. [Install it on Windows](#install-it-on-windows)
3. [Log a trade from a screenshot, step by step](#log-a-trade-from-a-screenshot-step-by-step)
4. [Other ways to add trades](#other-ways-to-add-trades)
5. [Every part of the PC app](#every-part-of-the-pc-app)
6. [See a trade on your TradingView chart](#see-a-trade-on-your-tradingview-chart)
7. [The website](#the-website)
8. [Your data and what goes online](#your-data-and-what-goes-online)
9. [Run it from source](#run-it-from-source)
10. [Run the tests](#run-the-tests)
11. [Contribute](#contribute)
12. [Licence](#licence)

## What is in this repository

| Folder | What is in it |
|---|---|
| `desktop/` | **The PC app**: the full journal for Windows, in Python with PySide6 (Qt) and SQLite |
| `tradingview/` | **The Pine Script** that draws a trade on a TradingView chart |
| `tools/` | Runs the PC tests, builds the Windows packages ([desktop/PACKAGING.md](desktop/PACKAGING.md)), and the licences of the parts they contain |
| `docs/` | The pictures on this page |

## Install it on Windows

You need 64-bit Windows 10 or 11 (Windows 11 on an ARM PC). No administrator rights are needed.

1. Go to https://afterbell-journal.vercel.app and press **Download**.
2. Right-click `Afterbell-Journal-Setup.zip` and choose **Extract All**.
3. In the unpacked folder, double-click **Install Afterbell Journal**.
4. Open **Afterbell Journal** from the Start menu or the Desktop.

If Windows says **Windows protected your PC**: the app isn't signed with a paid certificate, so Windows doesn't know the
publisher. Click **More info**, then **Run anyway**. On a PC with **Smart App Control** on, Windows may block it with no
way around it. Don't switch Smart App Control off for it.

The download is this code, version 1.1.0, with one setting changed: it looks for newer versions on the website. To run the code
as it is here, [run it from source](#run-it-from-source).

## Log a trade from a screenshot, step by step

You take a picture of TradingView's Orders panel and paste it into the PC app. The app reads the times, contracts, entry,
exits, stop loss and take profits from it and works out the result. The picture is read on your PC and never leaves it.

### 1. Install Tesseract, once

Reading pictures needs the free [Tesseract](https://github.com/tesseract-ocr/tesseract) program.

1. Open the Start menu, type `cmd` and open **Command Prompt**.
2. Paste this and press Enter:

   ```
   winget install UB-Mannheim.TesseractOCR
   ```

3. Click **Yes** when Windows asks. This step usually needs an administrator.
4. Close Afterbell Journal and open it again.

Without Tesseract you can still type trades in and import CSV files. A pasted picture is then just kept with the trade.

### 2. Open the right tab in TradingView

- Set TradingView to **English**: the app looks for the English column names.
- Wait until the trade has **closed**, so every order is in the table.
- Open the trading panel under the chart:

| You trade with | Open this tab |
|---|---|
| A live account or Tradovate | **Orders**, with **All** chosen, so filled and cancelled orders both show |
| TradingView Paper Trading | **Order history**. (Its Orders tab doesn't show when an order filled. If you use that one, add a picture of the **Activity log** too.) |

### 3. Take the screenshot

1. Press **Windows + Shift + S**.
2. Drag a box around the panel. These must be in it:
   - the **column names** at the top
   - **every order of the trade**: the entry, each exit, the stop loss and the take profits
   - the **Update Time** column, which says when each order filled
3. The picture is now on your clipboard. There is nothing to save.

This is what a good one looks like: 2 contracts bought, one sold at the first target and one at the second.

![A made-up Orders panel with four orders](docs/orders-panel.png)

A full-screen picture works too: the table is found by its column names. Make the panel tall enough that no order is
scrolled out of sight, and don't zoom the page out, because small text reads badly.

### 4. Paste it into a trade

1. In Afterbell Journal, go to **Journal** and press **+ New trade**.
2. Click the screenshots area and press **Ctrl + V**. You can also drop a picture file on it.
3. Wait a few seconds.

If something couldn't be read for certain, a window shows the table with those cells in **orange**. Click one to see the same
row from your own picture underneath. Type the right value, or press **Mark selected as checked** if it is right. Set
**Times in the pictures are in** to your chart's time zone, then press **Continue to review**.

### 5. Check the trade and apply it

The **Review trade** window shows the whole trade before anything is saved. This is what the picture above gives:

![The Review trade window for the made-up orders](docs/review-window.png)

Read it through and press **Apply**. The trade is saved with its picture. Then add your strategy, notes and tags. The result is
worked out from the fills, before commissions.

### If something goes wrong

| What you see | What to do |
|---|---|
| The picture is added, but nothing is read | Check that Tesseract is installed, that TradingView is in English, and that the column names are in the picture |
| **Continue to review** is greyed out | Point at it: it says why. Usually a column is missing, or the table doesn't show when the orders filled |
| The times are off | They were read in another time zone. Use **File → Import from Orders screenshot…** and choose your chart's time zone there |
| The trade shows as still open | The picture was taken before it closed. Take a new one and paste it into the same trade |
| None of the orders filled | Press **Fill in the trade** to log the trade you had planned |

For several pictures at once, press **Import → Orders screenshot…** on the Journal tab (or **File → Import from Orders screenshot…**). An order that is in two pictures is counted once.

## Other ways to add trades

- **Type it in.** With an entry, stop loss, take profit and risk, the app works out the risk to reward, the result in dollars
  and the R (how many times your risk you made or lost).
- **Import a CSV file** (**Import** on the Journal tab): Tradovate's reports, DeepCharts, or any other file where you say which
  column is which. You see every trade first and tick the ones to save. Fills are grouped into whole trades, and importing
  the same file twice adds nothing.
- **Read a chart screenshot.** Paste a TradingView chart into a trade and the app suggests the entry, stop loss and take profit
  from the coloured price labels. Nothing is filled in until you accept it.

What can't be read for certain is left blank or marked for you to check. It is never guessed.

## Every part of the PC app

### Journal

The trades of each month on the left, and the chosen trade on the right. For every trade you can keep:

- the account, symbol, exact futures contract, date, entry and exit time, and session (Sydney, Asian, London, New York)
- the entry, stop loss, take profit, risk, contracts, result and partial exits
- a strategy with its own **checklist**, which can stay open in a small window beside your chart
- tags, such as mistakes, a star rating for the setup, whether you followed your rules, and your own questions
- notes, and as many screenshots as you like
- a **Needs review** flag, to come back to it later

**View on chart** opens the trade's symbol and timeframe on TradingView in your browser. A Pine Script can
[draw the trade there](#see-a-trade-on-your-tradingview-chart).

### Review

- **Gallery**: your trades as cards with their screenshots, with filters. **Isolate** shows only the ones you pick.
- **Calendar**: each day's result. Click a day to see its trades.
- **Missed Reads**: setups you saw but didn't take, and what they would have made. They never count in your real stats.
- **Assistant**: ask things like "Best trades this year" or "Win rate by symbol". It is ordinary code that counts your own trades
  on your PC, not an AI.

![The calendar with made-up trades](docs/calendar.png)

### Stats

- A **weekly, monthly or all-time review**: what is working, which mistakes cost the most, and one thing to focus on.
- Win rate, average R, profit factor, expectancy, drawdown, Sharpe ratio and an equity curve.
- Tables by strategy, symbol, session, time of day, account and tag, and filters for all of them.

![The stats with made-up trades](docs/stats.png)

### Menus

- **File**: import an Orders screenshot or a CSV file, export the trades to CSV, save and restore a backup, and open the folder with your data.
- **Accounts** and **Tags**: change your accounts, tags, strategies, checklists, questions, symbols and timeframes.
- **View**: switch between the tabs, set the time zone while the journal is still empty, and choose one of five looks.
- **Help**: the version, the privacy notice, and a short report for the developer that holds no trades, notes or prices.

[desktop/README.md](desktop/README.md) explains every field and rule in detail.

## See a trade on your TradingView chart

[`tradingview/Journal-Trade-Overlay.pine`](tradingview/Journal-Trade-Overlay.pine) is a Pine Script indicator that draws one trade
on your chart: entry, stop loss, take profit and an optional partial, each with its price and R. You type the numbers in. It reads
nothing from your account and never touches an order.

**Add it, once**

1. Open [the script](tradingview/Journal-Trade-Overlay.pine) and copy everything in it.
2. In TradingView, open a chart and then the **Pine Editor**.
3. Start a new indicator, delete what is in it, and paste.
4. Save it as **Journal Trade Overlay**, then press **Add to chart**.

**Draw a trade**

1. In Afterbell Journal, open the trade and press **View on chart**.
2. On the chart, open the settings of **Journal Trade Overlay** and go to **Inputs**.
3. Type in the entry time (like `2026-03-10 08:00`), your journal's time zone (like `America/New_York`), the entry price, stop
   loss, take profit and direction.
4. Press **Ok**. If the trade is further back than the chart has loaded, use TradingView's **Go to** to jump to its date.

The stop loss and take profit must be on opposite sides of the entry. **Clear trade** in the same settings takes the drawing away.

## The website

https://afterbell-journal.vercel.app is the home of the Windows download. On it:

| Part | What it is |
|---|---|
| **Download** and **Install** | The Windows app in a zip, and how to install it |
| **If Windows shows a warning** | What the warning means, and how to scan the download first |
| **What you get** | A short list of what the app does |
| [**Log a trade from a screenshot**](https://afterbell-journal.vercel.app/screenshot-guide.html) | The guide above in more detail, with every case |
| **See the trade on your chart** | The Pine Script above, and how to add it |
| [**Terms of use**](https://afterbell-journal.vercel.app/terms.html) | The terms for the download and the website |

**How the download differs from this code.** The download looks for newer versions on the website and installs them. In this code
that is switched off (`UPDATE_URL` in `desktop/config.py` is empty). Nothing else is different.

## Your data and what goes online

| | |
|---|---|
| **Your journal is kept in** | `%APPDATA%\AfterbellJournal`: a SQLite database and a folder of screenshots |
| **Backups** | **File → Save a backup…** makes one file with everything. A dated copy is also kept each day you use it |
| **It goes online for** | nothing (the download from the website: its own updates) |

TradingView opens only when you press **View on
chart**, and the link holds only the symbol and timeframe.

Your trades, notes and screenshots are never sent anywhere.

This code doesn't update itself. To get a newer version, download the code again. To make your own installer, read
[desktop/PACKAGING.md](desktop/PACKAGING.md).

## Run it from source

You need Windows and Python 3.10 or newer. Double-click `desktop\Afterbell Journal.bat`. The first start sets up a private
Python environment in `desktop\.venv`.

## Run the tests

From this folder: `desktop\.venv\Scripts\python.exe -I -B -X utf8 tools/run_tests.py desktop`

The tests use temporary folders and never touch your own journal. Those that read pictures are skipped when Tesseract isn't
installed. All trades, orders and pictures in the tests are made up.

The main flows, from where you start to what the journal shows afterwards, are in `desktop/tests/test_key_flows.py`.

## Good to know

Afterbell Journal is not affiliated with or endorsed by TradingView, Tradovate, DeepCharts or any broker or prop firm. It is a
place to keep notes, not financial advice. Check important numbers against your broker's own records.

Qt and PySide6 are used under the LGPL 3. The Source Serif font has its own licence in `desktop/fonts/LICENSE.md`.

## Contribute

Bug reports, ideas and code are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) says how, and what the project will always leave out.
Please never post your real trades, account number or order IDs in an issue.

## Licence

[MIT](LICENSE). The Windows packages also contain Python, Qt and other parts with licences of their own, which are in
`tools/licences`.

Afterbell Journal isn't connected to TradingView, Tradovate or any broker. It is a journal, not financial advice.
