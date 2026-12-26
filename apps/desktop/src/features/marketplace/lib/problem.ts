import { HttpError } from "@/shared/api/http";

const PROBLEMS = [
  "item_changed",
  "built_in",
  "not_set_up",
  "other_account",
  "access_not_granted",
  "provider_unavailable",
  "refused",
  "timed_out",
  "browser",
  "not_https",
] as const;

export function problemOf(error: unknown) {
  if (!error || error === "cancelled") return null;
  const code = error instanceof HttpError ? error.code : error;
  return PROBLEMS.find((problem) => problem === code) ?? "failed";
}
