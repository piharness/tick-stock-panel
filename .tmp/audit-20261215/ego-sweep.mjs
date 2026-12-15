const fs = await import("node:fs/promises");
const OUT = "D:/DSH/tick-stock-panel/.tmp/audit-20261215/sweep.jsonl";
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
await page.cdp("Network.enable").catch(() => {});

const routes = [
  "/", "/watchlist", "/screener", "/factors", "/backtest", "/regime", "/lifecycle",
  "/kline-patterns", "/indices", "/data", "/decisions", "/chip", "/etf-intraday",
  "/etf-signals", "/ai-qa", "/settings",
  "/abnormal", "/bj30", "/concept-analysis", "/financials", "/industry-analysis",
  "/limit-ladder", "/lots", "/monitor", "/paper", "/playbook", "/review",
  "/shortline-radar", "/signals", "/stock-analysis", "/branding", "/dev",
];

for (const route of routes) {
  const rec = { route, at: new Date().toISOString() };
  try {
    // clear buffered events
    await page.events().catch(() => {});
    await page.goto("http://localhost:3018" + route);
    await page.waitForTimeout(3500);
    rec.url = await page.url();
    const info = await page.evaluate(() => {
      const text = document.body.innerText || "";
      const headings = [...document.querySelectorAll("h1,h2,h3,[role=heading]")]
        .map((e) => (e.textContent || "").trim())
        .filter(Boolean)
        .slice(0, 15);
      const anomalies = (text.match(/NaN|undefined|Infinity|Invalid Date|\[object Object\]/g) || []).slice(0, 12);
      return { len: text.length, text: text.slice(0, 1500), headings, anomalies };
    });
    Object.assign(rec, info);
    const evs = (await page.events()) || [];
    rec.errors = evs
      .filter(
        (e) =>
          e.method === "Runtime.exceptionThrown" ||
          e.method === "Log.entryAdded" ||
          (e.method === "Runtime.consoleAPICalled" && e.params?.type === "error") ||
          e.method === "Network.loadingFailed",
      )
      .slice(0, 12)
      .map((e) => {
        if (e.method === "Runtime.exceptionThrown")
          return "EXC: " + (e.params?.exceptionDetails?.exception?.description || e.params?.exceptionDetails?.text || "").slice(0, 400);
        if (e.method === "Log.entryAdded")
          return "LOG[" + e.params?.entry?.level + "]: " + (e.params?.entry?.text || "").slice(0, 400);
        if (e.method === "Runtime.consoleAPICalled")
          return "CONSOLE: " + (e.params?.args || []).map((a) => a.value ?? a.description ?? "").join(" ").slice(0, 400);
        if (e.method === "Network.loadingFailed")
          return "NETFAIL: " + (e.params?.errorText || "") + " " + (e.params?.type || "");
        return e.method;
      });
    rec.errorCount = rec.errors.length;
  } catch (err) {
    rec.err = String(err).slice(0, 300);
  }
  await fs.appendFile(OUT, JSON.stringify(rec) + "\n");
  console.log("DONE", route, rec.len ?? "-", "anom", rec.anomalies?.length ?? 0, "err", rec.errorCount ?? 0, rec.err ?? "");
}
console.log("sweep complete", routes.length);
