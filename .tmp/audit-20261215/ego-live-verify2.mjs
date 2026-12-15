const fs = await import("node:fs/promises");
const OUT = "D:/DSH/tick-stock-panel/.tmp/audit-20261215/live_verify2.jsonl";
await fs.writeFile(OUT, "");
const task = await taskSpace("TSP 重建后复验2");
const page = await task.page("p1");
await page.cdp("egoAutomated.disable").catch(() => {});
await page.cdp("Runtime.enable");
await page.cdp("Log.enable").catch(() => {});
const routes = [
  ["/etf-intraday", 6000],
  ["/indices", 16000],
];
for (const [route, waitMs] of routes) {
  const rec = { route, at: new Date().toISOString() };
  try {
    await page.events().catch(() => {});
    await page.goto("http://localhost:3018" + route, { timeout: 60000 });
    await page.waitForTimeout(waitMs);
    const info = await page.evaluate(() => {
      const text = document.body.innerText || "";
      const anomalies = (text.match(/NaN|undefined|Infinity|Invalid Date|\[object Object\]/g) || []).slice(0, 10);
      return { len: text.length, text: text.slice(0, 12000), anomalies };
    });
    Object.assign(rec, info);
    const evs = (await page.events()) || [];
    rec.errors = evs
      .filter((e) => e.method === "Runtime.exceptionThrown" || e.method === "Log.entryAdded" ||
        (e.method === "Runtime.consoleAPICalled" && e.params?.type === "error"))
      .slice(0, 8)
      .map((e) => String(e.method).slice(0, 120));
  } catch (err) {
    rec.err = String(err).slice(0, 300);
  }
  await fs.appendFile(OUT, JSON.stringify(rec) + "\n");
  console.log("DONE", route, rec.len ?? "-", "anom", rec.anomalies?.length ?? 0, "err", rec.errors?.length ?? 0, rec.err ?? "");
}
await task.finish({ keep: [] });
console.log("verify2 complete");
