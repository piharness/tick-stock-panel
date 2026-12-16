const task = await taskSpace(4);
await task.finish({ keep: [] });
console.log("finished");
