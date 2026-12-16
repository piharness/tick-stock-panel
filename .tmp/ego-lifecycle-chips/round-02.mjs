const spaces = await listTaskSpaces();
console.log(spaces.map((s) => ({ id: s.id, name: s.name, ownership: s.ownership })));
const entry = spaces.find((s) => s.name.includes("lifecycle chips"));
const task = entry.ownership === "user" ? await claimTaskSpace(entry.id) : await taskSpace(entry.id);
const page = task.page("p1");
await page.evaluate(() => {
  const el = [...document.querySelectorAll("h2, h3, div")].find((e) => e.textContent?.trim() === "筹码博弈：谁还在场");
  el?.scrollIntoView({ block: "start" });
});
await page.waitForTimeout(400);
console.log(await page.snapshot());
const shot = await page.screenshot({ path: "D:/DSH/tick-stock-panel/.tmp/lifecycle-chips-verdict-readout.png" });
console.log({ shot });
