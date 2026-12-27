# Contributing to Recap Journal

Thanks for helping. Recap Journal is in beta, so clear bug reports are as useful as code.

## Report a bug

Open an issue and say:

- which app: the PC app or the browser app
- what you did, what you expected, and what happened instead
- your Windows version or browser

**Never post your real trades.** Cover the account number, balance and order IDs in any picture, and don't attach your
journal or a backup. If a screenshot is read wrongly, a picture with made-up numbers that goes wrong in the same way is best.
**Help → Save a report for the developer…** in the PC app makes a short text without trades, notes or prices.

## Suggest a feature

Open an issue before you write a big change, so we can agree on it first. These stay as they are:

- **Everything stays on the person's own device.** No accounts, no tracking, no server.
- **No AI services and no API keys.**
- **No connection to a broker or to TradingView.** Trades are typed in, or read from the person's own screenshot, on their PC.
- **Nothing is guessed.** What can't be read for certain is left blank, with the reason.
- **No trade is lost or changed without asking.** A change to how journals are stored must open older journals.

## Make a change

1. Fork the repository and make a branch.
2. Set the apps up as in the [README](README.md#run-it-from-source).
3. Make one change per pull request, with a test that fails without it.
4. Run the tests:
   - PC app, from the top folder: `desktop\.venv\Scripts\python.exe -I -B -X utf8 tools/run_tests.py desktop`
   - Browser app: `cd phone`, then `npm test` and `npm run build`
5. Say in the pull request what changed and how you checked it. For something you can see, add a picture with made-up trades.

The tests use temporary folders, never your own journal. Install Tesseract to run the ones that read pictures.

## Code style

- Follow the code around your change. Python lines are about 120 characters at most.
- Say why in a comment when the code doesn't show it.
- Every trade, price, account and order number in tests and pictures must be made up.
- Green and red mean profit and loss. Otherwise use the colours that are already there, and try every look under **View**.

## Licence

Your contribution is published under the [MIT licence](LICENSE), like the rest of the project.
