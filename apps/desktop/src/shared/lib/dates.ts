export function shortTime(at: string | number) {
  const date = new Date(at);
  return date.toLocaleString([], {
    ...(date.toDateString() === new Date().toDateString()
      ? {}
      : { month: "short", day: "numeric" }),
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function timeAgo(seconds: number) {
  const format = new Intl.RelativeTimeFormat([], { numeric: "auto" });
  if (seconds < 60) return format.format(0, "second");
  if (seconds < 3_600)
    return format.format(-Math.floor(seconds / 60), "minute");
  if (seconds < 86_400)
    return format.format(-Math.floor(seconds / 3_600), "hour");
  return format.format(-Math.floor(seconds / 86_400), "day");
}

export function shortDate(at: string) {
  const date = new Date(at);
  return date.toLocaleDateString([], {
    ...(date.getFullYear() === new Date().getFullYear()
      ? {}
      : { year: "numeric" }),
    month: "short",
    day: "numeric",
  });
}
