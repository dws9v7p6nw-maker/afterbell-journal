// What the app is and does, and the report about errors. Every web address the app uses has to be listed under Privacy.
import { useState } from "react";
import { browser, report } from "../data/errors";
import { VERSION } from "../data/version";
import { FEEDBACK_LINK } from "../settings";
import { apple, giveFile, installed } from "./files";
import { ErrorBox, Heading, Next, useTask, useWide } from "./kit";

export function Report() {
  const task = useTask(), [saved, setSaved] = useState(false), wide = useWide();
  const text = report([`Browser: ${browser(navigator.userAgent)}`, `Window: ${innerWidth} x ${innerHeight}, ${wide ? "PC" : "phone"} layout, ${installed ? "installed" : "in the browser"}`, `Ready for offline use: ${navigator.serviceWorker?.controller ? "yes" : "no"}`]);
  return (
    <div className="group words">
      <p className="gf">The journal keeps a short list of its own errors in this browser. It is never sent by itself. Save it as a file if you want to pass it on. There is nothing about your trades or you in it.</p>
      <div className="btns"><button className="btn" disabled={task.busy} onClick={() => task.run(async () => { setSaved(false); setSaved(await giveFile(new File([text], "Recap Journal report.txt", { type: "text/plain" }))); })}>Save a report for the developer</button></div>
      {saved && <p className="gf" role="status">The report went to your {apple ? "chosen place" : "downloads"}.</p>}<ErrorBox text={task.error} />
      <details><summary>See exactly what is in it</summary><pre>{text}</pre></details>
    </div>
  );
}

export const About = () => (
  <>
    <Heading>About</Heading>
    <div className="group words">
      <p className="gf">Recap Journal, version {VERSION}. It is free.</p>
      <p className="gf">Recap Journal is not affiliated with or endorsed by TradingView, Tradovate or any broker or prop firm.</p>
      <p className="gf">It is a place to keep notes, not financial advice. Check important numbers against your broker’s own records.</p>
      {FEEDBACK_LINK && <a className="row" href={FEEDBACK_LINK} target="_blank" rel="noreferrer"><span className="grow">Send feedback</span><span className="chev"><Next /></span></a>}
    </div>
    <Heading>Privacy</Heading>
    <div className="group words">
      <p className="gf">Your trades, notes, screenshots and settings stay in this browser. They are never sent anywhere. There are no accounts, no ads and no tracking.</p>
      <p className="gf">The app only goes online for:</p>
      <ul className="gf">
        <li>its own files, from this website, and to see if there is a newer version</li>
      </ul>
      <p className="gf">As with any website, the company that hosts these (Vercel) can see your IP address, the time, what was asked for and the kind of browser you use.</p>
      <p className="gf">“View on chart” opens TradingView’s website, with the symbol and timeframe in the address.</p>
    </div>
  </>
);
