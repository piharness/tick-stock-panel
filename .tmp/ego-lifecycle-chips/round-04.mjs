const task = await taskSpace(4);
const page = task.page("p1");
const verdict = await page.evaluate(() => {
  const el = [...document.querySelectorAll("div,section")].find(
    (e) => e.textContent?.includes("筹码博弈：谁还在场") && e.textContent.length < 6000,
  );
  return el ? el.textContent : null;
});
console.log("VERDICT_CHIP:", verdict);
await page.goto("http://127.0.0.1:3018/lifecycle#evidence", { timeout: 30000 });
await page.waitForFunction(
  () => document.body.textContent?.includes("筹码校准：顶与底长什么样"),
  undefined,
  { timeout: 20000 },
);
const evidence = await page.evaluate(() => {
  const el = [...document.querySelectorAll("div,section")].find(
    (e) => e.textContent?.includes("筹码校准：顶与底长什么样") && e.textContent.length < 12000,
  );
  return el ? el.textContent : null;
});
console.log("EVIDENCE_CHIP:", evidence);
