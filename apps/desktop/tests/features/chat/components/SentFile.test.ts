// @vitest-environment jsdom
import { QueryClientProvider } from "@tanstack/react-query";
import { fetch } from "@tauri-apps/plugin-http";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import UserText from "@/features/chat/components/UserText";
import { filePart, type ContentPart } from "@/features/chat/lib/attachments";
import { queryClient } from "@/shared/api/queryClient";
import { sessionQueryOptions } from "@/shared/api/session";
import "@/i18n";

vi.mock("@tauri-apps/plugin-http", () => ({ fetch: vi.fn() }));

const SHA256 = "a".repeat(64);
let page: HTMLElement;
let root: Root;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("URL", {
    createObjectURL: () => "blob:cat",
    revokeObjectURL: () => {},
  });
  queryClient.setQueryData(sessionQueryOptions.queryKey, {
    accessToken: "token",
    expiresAt: Date.now() + 300_000,
  });
  page = document.createElement("div");
  document.body.append(page);
  root = createRoot(page);
});

afterEach(() => {
  act(() => root.unmount());
  page.remove();
  queryClient.clear();
  vi.mocked(fetch).mockReset();
  vi.unstubAllGlobals();
});

const show = (content: ContentPart[]) =>
  act(async () =>
    root.render(
      createElement(
        QueryClientProvider,
        { client: queryClient },
        createElement(UserText, { content }),
      ),
    ),
  );

const slides = filePart("slides.pdf", SHA256, "application/pdf");

const settled = (check: () => void) =>
  act(async () => void (await vi.waitFor(check)));

const click = (name: string) =>
  act(async () =>
    [...page.querySelectorAll("button")]
      .find(
        (button) =>
          (button.getAttribute("aria-label") ?? button.textContent) === name,
      )
      ?.click(),
  );

test("a sent picture is shown until it is deleted", async () => {
  vi.mocked(fetch).mockImplementation(async (_, init) =>
    init?.method === "DELETE"
      ? Response.json({ sha256: SHA256 })
      : new Response("cat", { headers: { "Content-Type": "image/png" } }),
  );

  await show([
    { type: "text", text: "What is this?" },
    filePart("cat.png", SHA256, "image/png"),
  ]);
  await settled(() => expect(page.querySelector("img")?.alt).toBe("cat.png"));
  await click("Delete cat.png");
  expect(page.textContent).toContain(
    "Delete cat.png? Zumi can't open it again.",
  );
  await click("Delete");

  expect(fetch).toHaveBeenLastCalledWith(
    expect.stringContaining(`/api/uploads/${SHA256}`),
    expect.objectContaining({ method: "DELETE" }),
  );
  await settled(() => expect(page.textContent).toContain("deleted"));
  expect(page.querySelector("img")).toBeNull();
  expect(page.querySelector("button")).toBeNull();

  await act(async () =>
    queryClient.invalidateQueries({ queryKey: ["upload", SHA256] }),
  );
  await settled(() => expect(page.querySelector("img")).not.toBeNull());
  expect(page.textContent).not.toContain("Delete cat.png?");
});

test("a file deleted earlier says so without being downloaded", async () => {
  vi.mocked(fetch).mockResolvedValue(new Response(null, { status: 404 }));

  await show([slides]);

  expect(fetch).toHaveBeenCalledWith(
    expect.stringContaining(`/api/uploads/${SHA256}/content`),
    expect.objectContaining({ method: "HEAD" }),
  );
  await settled(() => expect(page.textContent).toBe("slides.pdfdeleted"));
});

test("a file that couldn't be deleted stays and says so", async () => {
  vi.mocked(fetch).mockImplementation(async (_, init) =>
    init?.method === "DELETE"
      ? Response.json({ code: "uploads_unavailable" }, { status: 502 })
      : new Response(null, { headers: { "Content-Type": "application/pdf" } }),
  );

  await show([slides]);
  await click("Delete slides.pdf");
  await click("Delete");

  await settled(() =>
    expect(page.textContent).toContain(
      "The file couldn't be deleted. Try again.",
    ),
  );
});
