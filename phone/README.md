# Recap Journal

A free trading journal that runs in the browser. Everything stays on the person's own device: no accounts, no server database, no tracking, no connection to a broker. From 1000 pixels wide it has the PC layout (`src/ui/pc`), below that the phone layout. It keeps a short list of its own errors in the browser, which the person can save as a file (`src/data/errors.ts`); nothing sends it. It downloads nothing but its own files.

- Run it: `npm install`, then `npm run dev` and open http://localhost:3220
- Test it: `npm test`
- Build it: `npm run build` (the finished site is the `dist` folder; `vercel.json` has the settings for Vercel's free plan)
- Add a feedback link: fill in `FEEDBACK_LINK` in `src/settings.ts`

All trades in `tests/fixtures` and in "Look around with made-up trades" are made up.
