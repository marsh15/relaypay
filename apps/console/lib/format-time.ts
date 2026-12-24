const utc = new Intl.DateTimeFormat("en-IN", {
  dateStyle: "medium",
  timeStyle: "medium",
  hourCycle: "h23",
  timeZone: "UTC",
});

/** The one timestamp format in the console: every instant is shown, and labelled, in UTC. */
export function formatUtc(value: string): string {
  const instant = new Date(value);
  return Number.isNaN(instant.getTime()) ? value : `${utc.format(instant)} UTC`;
}
