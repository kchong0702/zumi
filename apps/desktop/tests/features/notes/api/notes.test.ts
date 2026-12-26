import { mockIPC } from "@tauri-apps/api/mocks";
import { fetch } from "@tauri-apps/plugin-http";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { fetchFile, openSavedCopy } from "@/features/notes/api/notes";
import { queryClient } from "@/shared/api/queryClient";

vi.mock("@tauri-apps/plugin-http");

const opened: unknown[] = [];

beforeEach(() => {
  vi.stubGlobal("window", globalThis);
  mockIPC((command, payload) => {
    if (command === "plugin:opener|open_url") opened.push(payload);
    if (command === "access_token")
      return { accessToken: "app-token", expiresIn: 300 };
  });
});

afterEach(() => {
  opened.length = 0;
  queryClient.clear();
  vi.unstubAllGlobals();
});

test("a note's file is fetched with the user's token and keeps its type", async () => {
  vi.mocked(fetch).mockResolvedValue(
    new Response("<svg/>", { headers: { "Content-Type": "image/svg+xml" } }),
  );

  const file = await fetchFile("Argo CD/a#b.svg", new AbortController().signal);

  expect(file.type).toBe("image/svg+xml");
  expect(await file.text()).toBe("<svg/>");
  expect(fetch).toHaveBeenLastCalledWith(
    expect.stringMatching(/\/api\/wiki\/files\/Argo%20CD\/a%23b\.svg$/),
    expect.objectContaining({
      headers: expect.objectContaining({ Authorization: "Bearer app-token" }),
    }),
  );
});

test("a saved copy opens in the browser by its link, which the app never follows", async () => {
  const link = "https://bucket.test/5e04?signature=abc";
  vi.mocked(fetch).mockResolvedValue(
    new Response(null, { status: 307, headers: { Location: link } }),
  );

  await openSavedCopy("5e04");

  expect(opened).toEqual([{ url: link }]);
  expect(fetch).toHaveBeenLastCalledWith(
    expect.stringMatching(/\/api\/sources\/5e04$/),
    expect.objectContaining({ maxRedirections: 0 }),
  );
});
