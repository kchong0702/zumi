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
