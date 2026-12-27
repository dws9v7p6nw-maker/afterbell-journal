# Recap Journal

A free trading journal. Everything you write stays on your own device: there is no account, no tracking, no AI and no
connection to a broker.

**Recap Journal is in beta.** Expect rough edges, check each trade before you save it, and make backups.

**Website and Windows download: https://recap-journal.vercel.app**

![A trade in the PC app](docs/journal.png)

*Every trade, price and order number in the pictures on this page is made up.*

**On this page**

1. [What is in this repository](#what-is-in-this-repository)
2. [Install it on Windows](#install-it-on-windows)
3. [Log a trade from a screenshot, step by step](#log-a-trade-from-a-screenshot-step-by-step)
4. [Other ways to add trades](#other-ways-to-add-trades)
5. [Every part of the PC app](#every-part-of-the-pc-app)
6. [The browser app](#the-browser-app)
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
| `phone/` | **The browser app**: a journal for a phone or a computer, in TypeScript with React. It keeps its own, separate journal |
| `tools/` | Runs the PC tests, builds the Windows packages ([desktop/PACKAGING.md](desktop/PACKAGING.md)), and the licences of the parts they contain |
| `docs/` | The pictures on this page |

## Install it on Windows

You need 64-bit Windows 10 or 11 (Windows 11 on an ARM PC). No administrator rights are needed.

1. Go to https://recap-journal.vercel.app and press **Download**.
2. Right-click `Recap-Journal-Setup.zip` and choose **Extract All**.
3. In the unpacked folder, double-click **Install Recap Journal**.
4. Open **Recap Journal** from the Start menu or the Desktop.

If Windows says **Windows protected your PC**: the app isn't signed with a paid certificate, so Windows doesn't know the
publisher. Click **More info**, then **Run anyway**. On a PC with **Smart App Control** on, Windows may block it with no
way around it. Don't switch Smart App Control off for it.

**The download is version 1.0.11, which is older than the code here and has parts this code doesn't:** see
[The website](#the-website). For exactly this code, [run it from source](#run-it-from-source).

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
4. Close Recap Journal and open it again.

Without Tesseract you can still type trades in. A pasted picture is then just kept with the trade.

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

1. In Recap Journal, go to **Journal** and press **+ New trade**.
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

For several pictures at once, press **Import** on the Journal tab (or **File → Import from Orders screenshot…**). An order that is in two pictures is counted once.

## Other ways to add trades

- **Type it in.** With an entry, stop loss, take profit and risk, the app works out the risk to reward, the result in dollars
  and the R (how many times your risk you made or lost).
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

**View on chart** opens the trade's symbol and timeframe on TradingView in your browser.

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

- **File**: import an Orders screenshot, export the trades to CSV, save and restore a backup, and open the folder with your data.
- **Accounts** and **Tags**: change your accounts, tags, strategies, checklists, questions, symbols and timeframes.
- **View**: switch between the tabs, set the time zone while the journal is still empty, and choose one of five looks.
- **Help**: the version, the privacy notice, and a short report for the developer that holds no trades, notes or prices.

[desktop/README.md](desktop/README.md) explains every field and rule in detail.

## The browser app

`phone/` is a smaller journal that runs in a browser. On a phone it can be added to the home screen, and it opens without a
connection. On a wide screen it has the PC layout, with stats.

It has the trades, calendar, gallery, missed reads, backups, looks, checklists and questions. Trades are typed in: it doesn't
read prices or orders from screenshots. **Look around with made-up trades** fills it with examples, which go when you add your own.

The website above doesn't host this app. To use it, run it yourself or put it on your own hosting:
see [phone/README.md](phone/README.md).

## The website

https://recap-journal.vercel.app is the home of the Windows download. On it:

| Part | What it is |
|---|---|
| **Download** and **Install** | The Windows app in a zip, and how to install it |
| **If Windows shows a warning** | What the warning means, and how to scan the download first |
| **What you get** | A short list of what the app does |
| [**Log a trade from a screenshot**](https://recap-journal.vercel.app/screenshot-guide.html) | The guide above in more detail, with every case |
| **View on chart in Chrome** | An optional Chrome extension and TradingView indicator that move the chart to the trade and draw it |
| [**Terms of use**](https://recap-journal.vercel.app/terms.html) | The terms for the download and the website |

**How the download differs from this code.** Version 1.0.11 on the website also has an economic news calendar from Forex Factory,
works with the Chrome extension, imports CSV files, updates itself, and reads a file from its maker that can switch features
off. None of these are in this code.

## Your data and what goes online

| | PC app | Browser app |
|---|---|---|
| **Your journal is kept in** | `%APPDATA%\RecapJournal`: a SQLite database and a folder of screenshots | that browser's own storage, on that device |
| **Backups** | **File → Save a backup…** makes one file with everything. A dated copy is also kept each day you use it | **Settings** makes one file with everything |
| **It goes online for** | nothing | its own files, from the website it is on |

Clearing the browser's data deletes the browser app's journal, so save backups. TradingView opens only when you press **View on
chart**, and the link holds only the symbol and timeframe.

Your trades, notes and screenshots are never sent anywhere.

This code doesn't update itself. To get a newer version, download the code again. To make your own installer, read
[desktop/PACKAGING.md](desktop/PACKAGING.md).

## Run it from source

**PC app** (Windows, Python 3.10 or newer): double-click `desktop\Recap Journal.bat`. The first start sets up a private
Python environment in `desktop\.venv`.

**Browser app** (Node.js 20.19 or newer):

```
cd phone
npm install
npm run dev
```

Then open http://localhost:3220.

## Run the tests

- PC app, from this folder: `desktop\.venv\Scripts\python.exe -I -B -X utf8 tools/run_tests.py desktop`
- Browser app: `cd phone`, then `npm test`

The tests use temporary folders and never touch your own journal. Those that read pictures are skipped when Tesseract isn't
installed. All trades, orders and pictures in the tests are made up.

The main flows, from where you start to what the journal shows afterwards, are in `desktop/tests/test_key_flows.py` and
`phone/tests/flows.test.ts`.

## Good to know

Recap Journal is not affiliated with or endorsed by TradingView, Tradovate, DeepCharts or any broker or prop firm. It is a
place to keep notes, not financial advice. Check important numbers against your broker's own records.

Qt and PySide6 are used under the LGPL 3. The Source Serif font has its own licence in `desktop/fonts/LICENSE.md`.

## Contribute

Bug reports, ideas and code are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) says how, and what the project will always leave out.
Please never post your real trades, account number or order IDs in an issue.

## Licence

[MIT](LICENSE). The Windows packages also contain Python, Qt and other parts with licences of their own, which are in
`tools/licences`.

Recap Journal isn't connected to TradingView, Tradovate or any broker. It is a journal, not financial advice.
