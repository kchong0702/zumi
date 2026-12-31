const DAY_MS = 86_400_000;

const formatOf = (currency: string) =>
  new Intl.NumberFormat([], {
    style: "currency",
    currency,
    currencyDisplay: "narrowSymbol",
  });

export const symbolOf = (currency: string) =>
  formatOf(currency)
    .formatToParts(0)
    .find(({ type }) => type === "currency")?.value;

export const money = (cost: number, currency: string) => {
  const amount = formatOf(currency);
  return cost > 0 && cost < 0.01
    ? `<${amount.format(0.01)}`
    : amount.format(cost);
};

export const percentOf = (cost: number, limit: number) =>
  Math.floor((cost * 100) / limit);

export const resetTime = (day: string) =>
  new Date(Date.parse(day) + DAY_MS).toLocaleTimeString([], {
    hour: "numeric",
    minute: "2-digit",
  });
