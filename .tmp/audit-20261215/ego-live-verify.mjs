const fs = await import("node:fs/promises");
const OUT = "D:/DSH/tick-stock-panel/.tmp/audit-20261215/live_verify.jsonl";
await fs.writeFile(OUT, "");
const task = await taskSpace("TSP 重建后页面实测");
const page = await task.page("p1");
await page.cdp("egoAutomated.disable").catch(() => {});
await page.cdp("Runtime.enable");
await page.cdp("Log.enable").catch(() => {});

const clickText = async (exact) => {
  return page.evaluate((t) => {
    const els = [...document.querySelectorAll("button,[role=tab],a")];
    const el = els.find((e) => (e.textContent || "").trim() === t);
    if (!el) return false;
    el.click();
    return true;
  }, exact);
};

const routes = [
  "/", "/regime", "/playbook", "/review", "/etf-signals", "/indices",
  "/lifecycle", "/etf-intraday", "/screener", "/ai-qa", "/stock-analysis",
];

for (const route of routes) {
  const rec = { route, at: new Date().toISOString() };
  try {
    await page.events().catch(() => {});
    await page.goto("http://localhost:3018" + route, { timeout: 60000 });
    await page.waitForTimeout(5000);
    if (route === "/lifecycle") {
      rec.clickedExec = await clickText("执行");
      await page.waitForTimeout(4000);
    }
    if (route === "/regime") {
      rec.clickedAll = await clickText("全部");
      await page.waitForTimeout(3500);
    }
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
      .map((e) => {
        if (e.method === "Runtime.exceptionThrown") return "EXC: " + (e.params?.exceptionDetails?.exception?.description || e.params?.exceptionDetails?.text || "").slice(0, 300);
        if (e.method === "Log.entryAdded") return "LOG[" + e.params?.entry?.level + "]: " + (e.params?.entry?.text || "").slice(0, 300);
        return "CONSOLE: " + (e.params?.args || []).map((a) => a.value ?? a.description ?? "").join(" ").slice(0, 300);
      });
  } catch (err) {
    rec.err = String(err).slice(0, 300);
  }
  await fs.appendFile(OUT, JSON.stringify(rec) + "\n");
  console.log("DONE", route, rec.len ?? "-", "anom", rec.anomalies?.length ?? 0, "err", rec.errors?.length ?? 0, rec.err ?? "");
}
await task.finish({ keep: [] });
console.log("live verify complete");
