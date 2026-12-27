import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { current, subscribe } from "../data/store";
import { Calendar } from "./calendar";
import { Gallery, GalleryTrade } from "./gallery";
import { mayLeave, useWide } from "./kit";
import { MissedForm, MissedPage } from "./missed";
import { Journal } from "./pc/journal";
import { CalendarPc, GalleryPc, MissedPc } from "./pc/review";
import { Stats } from "./pc/stats";
import { SettingsPage } from "./settings";
import { TradeForm, TradePage, Trades } from "./trades";

const here = () => location.hash.replace(/^#?\/?/, "");

export function App() {
  useSyncExternalStore(subscribe, current);
  const [route, setRoute] = useState(here), shown = useRef(route), wide = useWide();
  useEffect(() => {
    const changed = () => {
      const to = here();
      if (to === shown.current) return;
      if (!mayLeave()) { location.hash = `/${shown.current}`; return; }
      shown.current = to;
      setRoute(to);
      scrollTo(0, 0);
    };
    addEventListener("hashchange", changed);
    return () => removeEventListener("hashchange", changed);
  }, []);
  const [page, id = "", sub = ""] = route.split("/");
  if (page === "settings") return <SettingsPage page={id} id={sub} />;
  if (wide) return page === "gallery" ? <GalleryPc /> : page === "calendar" ? <CalendarPc /> : page === "missed" ? <MissedPc id={id === "new" ? "" : id} /> : page === "stats" ? <Stats /> : <Journal id={page === "trade" ? id : ""} />;
  if (page === "trade") return sub === "edit" ? <TradeForm key={id} id={id} /> : <TradePage key={id} id={id} />;
  if (page === "new") return <TradeForm key="new" id="" />;
  if (page === "calendar" || page === "stats") return <Calendar />;
  if (page === "missed") return id ? <MissedForm key={id} id={id === "new" ? "" : id} /> : <MissedPage />;
  if (page === "gallery") return id ? <GalleryTrade key={id} id={id} start={+sub || 0} /> : <Gallery />;
  return <Trades key={page} flagged={page === "flagged"} />;
}
