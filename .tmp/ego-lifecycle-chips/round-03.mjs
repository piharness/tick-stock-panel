const task = await taskSpace(4);
const page = task.page("p1");
await page.waitForTimeout(800);
const shot = await page.screenshot({ path: "D:/DSH/tick-stock-panel/.tmp/lifecycle-chips-verdict-readout.png" });
console.log({ shot });
