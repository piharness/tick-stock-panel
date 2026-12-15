const fs = await import("node:fs/promises");
const OUT = "D:/DSH/tick-stock-panel/.tmp/audit-20261215/sweep2.jsonl";
await fs.writeFile(OUT, "");
const SPACE_ID = 2;
const entry = (await listTaskSpaces()).find((s) => s.id === SPACE_ID);
const task = !entry
  ? await taskSpace("TSP 页面审计")
  : entry.ownership === "user"
    ? await claimTaskSpace(SPACE_ID)
    : entry.ownership === "agentDelegatedToUser"
      ? await takeOverTaskSpace(SPACE_ID)
      : await taskSpace(SPACE_ID);
const page = (await task.pages())[0] ?? (await task.adopt((await task.tabs())[0].page));
await page.cdp("egoAutomated.disable").catch(() => {});
await page.cdp("Runtime.enable");
await page.cdp("Log.enable").catch(() => {});

const routes = [
  "/lifecycle", "/indices", "/abnormal", "/bj30", "/review", "/signals",
  "/regime", "/decisions", "/data", "/etf-intraday", "/etf-signals", "/ai-qa",
  "/settings", "/financials", "/lots", "/monitor", "/playbook", "/shortline-radar",
  "/kline-patterns", "/screener", "/watchlist", "/factors",
];

for (const route of routes) {
  const rec = { route, at: new Date().toISOString() };
  try {
    await page.events().catch(() => {});
    await page.goto("http://localhost:3018" + route, { timeout: 60000 });
    await page.waitForTimeout(8000);
    rec.url = await page.url();
    const info = await page.evaluate(() => {
      const text = document.body.innerText || "";
      const heads = [...document.querySelectorAll("h1,h2,h3")]
        .map((e) => (e.textContent || "").trim())
        .filter(Boolean)
        .slice(0, 12);
      const anomalies = (text.match(/NaN|undefined|Infinity|Invalid Date|\[object Object\]|Failed to fetch|请求失败|加载失败/g) || []).slice(0, 12);
      const api = performance
        .getEntriesByType("resource")
        .filter((e) => String(e.name).includes("/api/"))
        .map((e) => ({ u: String(e.name).replace(location.origin, ""), d: Math.round(e.duration), s: e.transferSize }))
        .sort((a, b) => b.d - a.d)
        .slice(0, 12);
      return { len: text.length, text: text.slice(0, 2500), heads, anomalies, api };
    });
    Object.assign(rec, info);
    const evs = (await page.events()) || [];
    rec.errors = evs
      .filter(
        (e) =>
          e.method === "Runtime.exceptionThrown" ||
          e.method === "Log.entryAdded" ||
          (e.method === "Runtime.consoleAPICalled" && e.params?.type === "error"),
      )
      .slice(0, 10)
      .map((e) => {
        if (e.method === "Runtime.exceptionThrown")
          return "EXC: " + (e.params?.exceptionDetails?.exception?.description || e.params?.exceptionDetails?.text || "").slice(0, 300);
        if (e.method === "Log.entryAdded") return "LOG[" + e.params?.entry?.level + "]: " + (e.params?.entry?.text || "").slice(0, 300);
        return "CONSOLE: " + (e.params?.args || []).map((a) => a.value ?? a.description ?? "").join(" ").slice(0, 300);
      });
    rec.errorCount = rec.errors.length;
  } catch (err) {
    rec.err = String(err).slice(0, 300);
  }
  await fs.appendFile(OUT, JSON.stringify(rec) + "\n");
  console.log("DONE", route, rec.len ?? "-", "anom", rec.anomalies?.length ?? 0, "err", rec.errorCount ?? 0, rec.err ?? "");
}
console.log("sweep2 complete", routes.length);
