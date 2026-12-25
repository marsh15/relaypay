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

/** The time between two instants in its two largest units, such as "3 days 4 hours". */
export function formatGap(from: string, to: string): string {
  const minutes = Math.round(Math.abs(Date.parse(to) - Date.parse(from)) / 60_000);
  const units: Array<[count: number, unit: string]> = [
    [Math.floor(minutes / 1440), "day"],
    [Math.floor(minutes / 60) % 24, "hour"],
    [minutes % 60, "minute"],
  ];
  const shown = units.filter(([count]) => count > 0).slice(0, 2);
  return shown.map(([count, unit]) => `${count} ${unit}${count === 1 ? "" : "s"}`).join(" ") || "under a minute";
}
