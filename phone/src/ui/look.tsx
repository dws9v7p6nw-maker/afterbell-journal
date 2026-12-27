// The colours. Each look is one set of values in looks.css; the choice is kept on this device only. public/look.js puts it
// on the page before anything is drawn, so there is no flash of another look.
import { useState } from "react";
import type { Choices } from "../data/types";
import { Chips } from "./kit";

export const LOOKS = [["classic", "Classic"], ["current", "Serif"], ["original", "Original"], ["terminal", "Terminal"], ["maison", "Maison"], ["ledger", "Ledger"]] as const;
type Look = (typeof LOOKS)[number][0];
type Mode = "system" | "light" | "dark";
const root = document.documentElement;
const chosenLook = (): Look => LOOKS.find(([l]) => l === root.dataset.look)?.[0] ?? "current";
const chosenMode = (): Mode => (root.dataset.mode === "light" || root.dataset.mode === "dark" ? root.dataset.mode : "system");

/** The bar at the top of a phone takes the colour of the page. */
export function colourBar() {
  const colour = getComputedStyle(root).getPropertyValue("--bg").trim();
  document.querySelectorAll<HTMLMetaElement>("meta[name=theme-color]").forEach((m) => { m.removeAttribute("media"); m.content = colour; });
}
matchMedia("(prefers-color-scheme: light)").addEventListener("change", colourBar);

function choose(name: "look" | "mode", value: string, usual: string) {
  if (value === usual) delete root.dataset[name]; else root.dataset[name] = value;
  try { localStorage.setItem(`journal-${name}`, value); } catch { /* it still applies until the page is closed */ }
  colourBar();
}

export const choices = (): Choices => ({ look: chosenLook(), mode: chosenMode() });
export function putChoices({ look, mode }: Choices) {
  choose("look", look, "current"); choose("mode", mode, "system");
}

export const lookName = () => LOOKS.find(([l]) => l === chosenLook())![1];

export function LookPicker() {
  const [look, setLook] = useState(chosenLook), [mode, setMode] = useState(chosenMode);
  return (
    <>
      <div className="looks">
        {LOOKS.map(([l, name]) => (
          <button key={l} data-look={l} data-mode={l === "current" && mode !== "system" ? mode : undefined} aria-pressed={l === look} onClick={() => { choose("look", l, "current"); setLook(l); }}>
            <b>{name}</b><span><i className="win">120.00</i><i className="loss">−40.00</i></span>
          </button>
        ))}
      </div>
      {look === "current" && (
        <div className="row"><span className="k">Light or dark</span>
          <Chips<Mode> options={[["system", "Automatic"], ["light", "Light"], ["dark", "Dark"]]} value={mode} onChange={(m) => { if (m) { choose("mode", m, "system"); setMode(m); } }} /></div>
      )}
    </>
  );
}
