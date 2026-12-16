const task = await taskSpace("lifecycle chips improve verification");
const page = task.page("p1");
await page.goto("http://127.0.0.1:3018/lifecycle");
await page.waitForSelector("text=筹码博弈：谁还在场", { state: "visible", timeout: 30000 });
const snap = await page.snapshot();
console.log(snap);
const shot = await page.screenshot({ path: "D:/DSH/tick-stock-panel/.tmp/lifecycle-chips-verdict.png" });
console.log({ shot });
