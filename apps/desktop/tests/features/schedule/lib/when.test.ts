import { expect, test } from "vitest";
import i18n from "@/i18n";
import type { When } from "@/features/schedule/api/schedules";
import { describeWhen, placeOf } from "@/features/schedule/lib/when";

const time = new Date("2024-01-01T08:00").toLocaleTimeString([], {
  hour: "2-digit",
  minute: "2-digit",
});

test.each<[When, string]>([
  [
    {
      repeats: "weekly",
      days: [
        "sunday",
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
      ],
      time: "08:00",
    },
    `Every day at ${time}`,
  ],
  [
    {
      repeats: "weekly",
      days: ["monday", "tuesday", "wednesday", "thursday", "friday"],
      time: "08:00",
    },
    `Every weekday at ${time}`,
  ],
  [
    { repeats: "weekly", days: ["friday", "monday"], time: "08:00" },
    `Every Monday and Friday at ${time}`,
  ],
  [
    { repeats: "monthly", day: 1, time: "08:00" },
    `Every month on day 1 at ${time}`,
  ],
  [
    { repeats: "monthly", day: 31, time: "08:00" },
    `Every month on day 31 or the last day, at ${time}`,
  ],
])("%o reads as %s", (when, words) => {
  expect(describeWhen(i18n.t, when)).toBe(words);
});

test("a one-off names its own day, whatever the timezone", () => {
  expect(
    describeWhen(i18n.t, {
      repeats: "once",
      date: "2027-01-05",
      time: "08:00",
    }),
  ).toMatch(/^Once, on .*5.*2027 at /);
});

test("a place is named only for a job in another timezone", () => {
  expect(placeOf("America/New_York")).toBe("New York");
  expect(placeOf(Intl.DateTimeFormat().resolvedOptions().timeZone)).toBeNull();
});
