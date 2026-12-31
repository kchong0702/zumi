import { mockIPC } from "@tauri-apps/api/mocks";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { queryClient } from "@/shared/api/queryClient";
import { sessionQueryOptions } from "@/shared/api/session";

const issued: string[] = [];

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("window", globalThis);
  mockIPC((command) => {
    if (command !== "access_token") return;
    issued.push(`token-${issued.length + 1}`);
    return { accessToken: issued.at(-1), expiresIn: 300 };
  });
});

afterEach(() => {
  issued.length = 0;
  queryClient.clear();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("an access token is reused until a minute before it expires", async () => {
  const tokenAfter = async (ms: number) => {
    vi.advanceTimersByTime(ms);
    return (await queryClient.fetchQuery(sessionQueryOptions))?.accessToken;
  };

  expect(await tokenAfter(0)).toBe("token-1");
  expect(await tokenAfter(239_000)).toBe("token-1");
  expect(await tokenAfter(1_000)).toBe("token-2");
});
