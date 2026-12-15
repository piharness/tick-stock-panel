const SPACE_ID = 2;
const entry = (await listTaskSpaces()).find((s) => s.id === SPACE_ID);
if (!entry) {
  console.log("no task space 2");
} else {
  const task =
    entry.ownership === "user"
      ? await claimTaskSpace(SPACE_ID)
      : entry.ownership === "agentDelegatedToUser"
        ? await takeOverTaskSpace(SPACE_ID)
        : await taskSpace(SPACE_ID);
  await task.finish({ keep: [] });
  console.log("finished task space", SPACE_ID);
}
