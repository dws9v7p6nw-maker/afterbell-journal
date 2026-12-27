// Files the journal hands to the device.
import { tradesCsv } from "../data/export";
import { current } from "../data/store";

/** An iPhone or iPad. */
export const apple = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);

/** Opened from the Home Screen or as an installed app, not in a browser tab. */
export const installed = matchMedia("(display-mode: standalone)").matches || (navigator as { standalone?: boolean }).standalone === true;

/** False: the person closed the share sheet, so nothing was saved. */
export async function giveFile(file: File): Promise<boolean> {
  if (apple && navigator.canShare?.({ files: [file] })) {
    try { await navigator.share({ files: [file] }); return true; } catch (e) {
      if ((e as Error).name === "AbortError") return false;
      if ((e as Error).name === "NotAllowedError") throw new Error("The file is ready. Press the button again to save it.");   // getting it ready took longer than a tap counts for
      throw new Error("The file couldn’t be handed to your device. Nothing was saved: try again.");
    }
  }
  const url = URL.createObjectURL(file), a = document.createElement("a");
  a.href = url; a.download = file.name;
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
  return true;
}

export async function exportCsv() {
  const trades = current().trades.filter((t) => t.source !== "sample");
  if (!trades.length) { alert("There are no trades of your own to export yet."); return; }
  try { await giveFile(new File([tradesCsv(trades, current().config)], "trades.csv", { type: "text/csv" })); } catch (e) { alert((e as Error).message); }
}
