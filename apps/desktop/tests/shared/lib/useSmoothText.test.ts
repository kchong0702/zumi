// @vitest-environment jsdom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { useSmoothText } from "@/shared/lib/useSmoothText";

let page: HTMLElement;
let root: Root;
let reducedMotion: boolean;

function Reply({ text }: { text: string }) {
  return useSmoothText(text);
}

const receive = (text: string) =>
  act(() => root.render(createElement(Reply, { text })));

const wait = (ms: number) => act(() => vi.advanceTimersByTime(ms));

const shown = () => page.textContent?.length;

beforeEach(() => {
  reducedMotion = false;
  vi.useFakeTimers();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("matchMedia", () => ({ matches: reducedMotion }));
  page = document.body.appendChild(document.createElement("div"));
  root = createRoot(page);
});

afterEach(() => {
  act(() => root.unmount());
  page.remove();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("a reply that is already there shows at once", () => {
  receive("a".repeat(500));

  expect(shown()).toBe(500);
});

test("new text types out at a steady speed, to its end", () => {
  receive("a");
  receive("a".repeat(49));
  expect(shown()).toBe(1);

  wait(200);
  expect(shown()).toBe(25);

  wait(200);
  expect(shown()).toBe(49);
});

test("a long piece types faster, so the reply doesn't fall behind", () => {
  receive("a");
  receive("a".repeat(5001));

  wait(1000);
  expect(shown()).toBeGreaterThan(4000);

  wait(2000);
  expect(shown()).toBe(5001);
});

test("typing goes on when more text comes while it types", () => {
  receive("a");
  receive("a".repeat(31));
  wait(100);
  receive("a".repeat(61));
  expect(shown()).toBe(13);

  wait(500);
  expect(shown()).toBe(61);
});

test("a user who asked for less motion sees each piece at once", () => {
  reducedMotion = true;
  receive("a");
  receive("a".repeat(500));

  expect(shown()).toBe(500);
});

test("an emoji shows whole or not yet", () => {
  receive("a");
  receive("aaaaaa🎉 done");

  wait(50);
  expect(page.textContent).toBe("aaaaaa");

  wait(50);
  expect(page.textContent).toBe("aaaaaa🎉 done");
});
