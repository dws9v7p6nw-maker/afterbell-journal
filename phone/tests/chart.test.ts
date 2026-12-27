// View on chart: the link holds the symbol and the timeframe, and nothing else about the trade.
import { expect, test } from "vitest";
import { chartUrl } from "../src/data/chart";
import { freshConfig, symbolItem } from "../src/data/store";

test("the link to the chart", () => {
  const mnq = symbolItem("MNQ"), config = { ...freshConfig(), symbols: [mnq] };
  const trade = { symbolId: mnq.id, contract: "", date: "2026-12-04", images: [{ id: "p", timeframe: "4H" }] };
  expect(chartUrl(trade, config)).toBe("https://www.tradingview.com/chart/?symbol=CME_MINI%3AMNQZ2026&interval=240");
  expect(chartUrl({ ...trade, images: [] }, config)).toBe("https://www.tradingview.com/chart/?symbol=CME_MINI%3AMNQZ2026&interval=15");
});
