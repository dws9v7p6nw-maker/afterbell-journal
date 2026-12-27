import "./looks.css";
import "./style.css";
import "./pc.css";
import { Component, StrictMode, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { note, watchErrors } from "../data/errors";
import { load } from "../data/store";
import { Report } from "./about";
import { App } from "./App";
import { ErrorBox, Heading, Screen } from "./kit";
import { colourBar } from "./look";
import { useBackup } from "./settings";

/** In place of a screen that can't be shown. Reloading starts at the first screen, so one broken page can't lock anyone out. */
function Stopped({ title, text }: { title: string; text: string }) {
  const b = useBackup();
  return (
    <Screen tab="" bare title={title}>
      <p className="told" role="alert">{text}</p>
      <div className="btns"><button className="btn primary" onClick={() => { location.hash = ""; location.reload(); }}>Reload</button><button className="btn" disabled={b.busy} onClick={b.backUp}>Save a backup</button></div>
      {b.saved && <p className="gf edge" role="status">{b.saved}</p>}<ErrorBox text={b.error} />
      <Heading>Tell the developer</Heading>
      <Report />
    </Screen>
  );
}
/** A mistake in the app stops the screen, not the journal: what was saved is still there. */
class Guard extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  componentDidCatch(e: unknown) { note("screen", e); this.forceUpdate(); }      // so the report on the screen has it too
  render() { return this.state.failed ? <Stopped title="Something went wrong" text="This screen stopped working. Everything you saved is still in your journal." /> : this.props.children; }
}

watchErrors();
colourBar();
const root = createRoot(document.getElementById("root")!);
load().then(() => root.render(<StrictMode><Guard><App /></Guard></StrictMode>), (e) => {
  console.error(e);
  note("start", e);
  root.render(<Stopped title="The journal can’t be opened" text={e instanceof Error && e.name === "Error" ? e.message : "This browser isn’t letting the journal read its storage. Private windows often block it: open this page in a normal window. If it is open in another tab, close that tab first."} />);
});

if (import.meta.env.PROD && "serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch((e) => { console.error("Offline use isn’t available:", e); note("offline", e); });
