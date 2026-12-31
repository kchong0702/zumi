// @vitest-environment jsdom
import { QueryClientProvider } from "@tanstack/react-query";
import { fetch } from "@tauri-apps/plugin-http";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import AskBox from "@/features/chat/components/AskBox";
import { threadQueryOptions } from "@/features/chat/queries/chat";
import { useChatStore } from "@/features/chat/state/chatStore";
import { preferencesQueryOptions } from "@/shared/api/preferences";
import { queryClient } from "@/shared/api/queryClient";
import { sessionQueryOptions } from "@/shared/api/session";
import "@/i18n";
import { preferences } from "../../../shared/preferences";

vi.mock("@tauri-apps/plugin-http", () => ({ fetch: vi.fn() }));

const SHA256 = "a".repeat(64);
let page: HTMLElement;
let root: Root;

beforeEach(async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  queryClient.setQueryData(sessionQueryOptions.queryKey, {
    accessToken: "token",
    expiresAt: Date.now() + 300_000,
  });
  queryClient.setQueryData(threadQueryOptions().queryKey, { id: "general" });
  page = document.createElement("div");
  document.body.append(page);
  root = createRoot(page);
  await act(async () =>
    root.render(
      createElement(
        QueryClientProvider,
        { client: queryClient },
        createElement(AskBox, { variant: "chat" }),
      ),
    ),
  );
});

afterEach(() => {
  act(() => root.unmount());
  page.remove();
  queryClient.clear();
  useChatStore.setState(useChatStore.getInitialState());
  vi.mocked(fetch).mockReset();
  vi.unstubAllGlobals();
});

const pick = (...files: File[]) =>
  act(async () => {
    const input = page.querySelector<HTMLInputElement>("input[type=file]");
    if (!input) return;
    Object.defineProperty(input, "files", { value: files, configurable: true });
    Object.defineProperty(input, "value", { value: "", writable: true });
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });

const button = (name: string) =>
  page.querySelector<HTMLButtonElement>(`button[aria-label="${name}"]`);

test("a picked file is uploaded and goes with the message", async () => {
  let answer: (response: Response) => void = () => {};
  vi.mocked(fetch).mockReturnValue(
    new Promise((resolve) => {
      answer = resolve;
    }),
  );
  const slides = new File(["%PDF-"], "slides.pdf", { type: "application/pdf" });

  await pick(slides);
  expect(button("Send message")?.disabled).toBe(true);
  await act(async () =>
    answer(Response.json({ sha256: SHA256, mediaType: "application/pdf" })),
  );
  await act(async () => button("Send message")?.click());

  expect(fetch).toHaveBeenCalledWith(
    expect.stringContaining("/api/uploads"),
    expect.objectContaining({
      method: "POST",
      body: slides,
      headers: expect.objectContaining({ "Content-Type": "application/pdf" }),
    }),
  );
  expect(useChatStore.getState().runs[0]?.content).toEqual([
    {
      type: "document",
      source: {
        type: "file",
        value: SHA256,
        provider: "zumi",
        mimeType: "application/pdf",
      },
      metadata: { filename: "slides.pdf" },
    },
  ]);
  expect(page.textContent).not.toContain("slides.pdf");
});

const picture = (width: number, height: number) => {
  const drawn = new Blob(["smaller"], { type: "image/jpeg" });
  const canvas = vi.fn(function () {
    return {
      getContext: () => ({ fillRect: vi.fn(), drawImage: vi.fn() }),
      convertToBlob: async () => drawn,
    };
  });
  vi.stubGlobal("createImageBitmap", async () => ({ width, height }));
  vi.stubGlobal("OffscreenCanvas", canvas);
  vi.mocked(fetch).mockImplementation(async () =>
    Response.json({ sha256: SHA256, mediaType: "image/png" }),
  );
  return { canvas, drawn };
};

const uploaded = () =>
  vi
    .mocked(fetch)
    .mock.calls.filter(([url]) => String(url).endsWith("/api/uploads"))
    .map(([, init]) => init?.body);

test("a dropped picture is sent as it is and marked as a picture", async () => {
  const { canvas } = picture(800, 600);
  const cat = new File(["x"], "cat.png", { type: "image/png" });
  const drop = new Event("drop");
  Object.assign(drop, { dataTransfer: { types: ["Files"], files: [cat] } });

  await act(async () => void window.dispatchEvent(drop));
  await act(async () => button("Send message")?.click());

  expect(uploaded()).toEqual([cat]);
  expect(canvas).not.toHaveBeenCalled();
  expect(useChatStore.getState().runs[0]?.content).toEqual([
    {
      type: "image",
      source: {
        type: "file",
        value: SHA256,
        provider: "zumi",
        mimeType: "image/png",
      },
      metadata: { filename: "cat.png" },
    },
  ]);
});

test("a file deleted earlier is there again once it is attached again", async () => {
  vi.mocked(fetch).mockImplementation(async () =>
    Response.json({ sha256: SHA256, mediaType: "application/pdf" }),
  );
  const deleted = ["upload", SHA256, false];
  queryClient.setQueryData(deleted, null);

  await pick(new File(["%PDF-"], "slides.pdf", { type: "application/pdf" }));

  expect(queryClient.getQueryState(deleted)?.isInvalidated).toBe(true);
});

test("dragging files over the window says to drop them", async () => {
  const over = new Event("dragover");
  Object.assign(over, { dataTransfer: { types: ["Files"] } });

  await act(async () => void window.dispatchEvent(over));

  expect(page.textContent).toContain("Drop files to attach them");
});

test.each([
  { why: "a big picture", type: "image/png", width: 8000, height: 4000 },
  { why: "a moving picture", type: "image/gif", width: 800, height: 600 },
  { why: "a kind no model reads", type: "image/heic", width: 800, height: 600 },
])("$why is redrawn before it is uploaded", async ({ type, width, height }) => {
  const { canvas, drawn } = picture(width, height);

  await pick(new File(["x"], "photo", { type }));

  expect(uploaded()).toEqual([drawn]);
  expect(canvas).toHaveBeenCalledWith(
    Math.min(width, 2000),
    Math.min(height, 1000),
  );
});

test("a picture that can't be opened says so", async () => {
  picture(1, 1);
  vi.stubGlobal("createImageBitmap", async () => {
    throw new Error("broken");
  });

  await pick(new File(["x"], "photo.png", { type: "image/png" }));

  expect(page.textContent).toContain("Zumi can't read this kind of file.");
  expect(uploaded()).toEqual([]);
});

test.each([
  { what: "a screenshot", types: ["Files"], attached: 1 },
  {
    what: "text from Word, which brings a picture of itself",
    types: ["text/plain", "text/html", "Files"],
    attached: 0,
  },
])("pasting $what attaches $attached files", async ({ types, attached }) => {
  picture(800, 600);
  const paste = new Event("paste", { bubbles: true, cancelable: true });
  const file = new File(["x"], "image.png", { type: "image/png" });
  Object.assign(paste, { clipboardData: { types, files: [file] } });

  await act(
    async () => void page.querySelector("textarea")?.dispatchEvent(paste),
  );

  expect(uploaded()).toHaveLength(attached);
  expect(paste.defaultPrevented).toBe(attached === 1);
});

test("a file Zumi can't read says so and holds the message until it is removed", async () => {
  vi.mocked(fetch).mockResolvedValue(
    Response.json({ code: "unsupported_file" }, { status: 415 }),
  );

  await pick(new File(["x"], "photo.png"));
  expect(page.textContent).toContain("Zumi can't read this kind of file.");
  expect(button("Send message")?.disabled).toBe(true);
  await act(async () => button("Remove photo.png")?.click());

  expect(page.textContent).not.toContain("photo.png");
});

test("a file that is too big, or one too many, is never uploaded", async () => {
  vi.mocked(fetch).mockImplementation(async () =>
    Response.json({ sha256: SHA256, mediaType: "application/pdf" }),
  );
  const big = new File([], "big.pdf");
  Object.defineProperty(big, "size", { value: 20_000_001 });

  await pick(
    big,
    ...Array.from(
      { length: 10 },
      (_, index) => new File(["x"], `${index}.txt`),
    ),
  );

  expect(page.textContent).toContain("This file is over 20 MB.");
  expect(page.textContent).toContain("A message can have up to 10 files.");
  expect(uploaded()).toHaveLength(9);
});

test("Home suggests research only while Research is on", async () => {
  await act(async () =>
    root.render(
      createElement(
        QueryClientProvider,
        { client: queryClient },
        createElement(AskBox, { variant: "home" }),
      ),
    ),
  );
  const placeholder = () => page.querySelector("textarea")?.placeholder;
  expect(placeholder()).toContain("research a topic");

  await act(async () => {
    queryClient.setQueryData(preferencesQueryOptions.queryKey, {
      ...preferences,
      capabilitiesOff: ["research"],
    });
    await new Promise((resolve) => setTimeout(resolve));
  });
  expect(placeholder()).toBe("Ask anything, plan your day, or add a task...");
});

test("with Research off the modes are gone and a mode chosen before is not used", async () => {
  const input = page.querySelector("textarea");
  const modes = () => page.textContent?.includes("Deep research");
  await act(async () => useChatStore.getState().setMode("deep_research"));
  expect(modes()).toBe(true);

  await act(async () => {
    queryClient.setQueryData(preferencesQueryOptions.queryKey, {
      ...preferences,
      capabilitiesOff: ["research"],
    });
    await new Promise((resolve) => setTimeout(resolve));
  });
  expect(modes()).toBe(false);

  await act(async () => {
    Object.getOwnPropertyDescriptor(
      HTMLTextAreaElement.prototype,
      "value",
    )?.set?.call(input, "What is a pod?");
    input?.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await act(async () => button("Send message")?.click());

  expect(useChatStore.getState().runs[0]).toMatchObject({
    content: [{ type: "text", text: "What is a pod?" }],
    mode: "normal",
  });
});
