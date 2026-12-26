import { mockIPC } from "@tauri-apps/api/mocks";
import { fetch } from "@tauri-apps/plugin-http";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  addToNoteMutationOptions,
  undoAddToNoteMutationOptions,
} from "@/features/chat/queries/experiments";
import { notesQueryOptions } from "@/shared/api/notes";
import { queryClient } from "@/shared/api/queryClient";

vi.mock("@tauri-apps/plugin-http");

const loaded = [notesQueryOptions.queryKey, ["note", "K8s/Pods.md"]];

beforeEach(() => {
  vi.stubGlobal("window", globalThis);
  mockIPC((command) => {
    if (command === "access_token")
      return { accessToken: "app-token", expiresIn: 300 };
  });
  for (const key of loaded) queryClient.setQueryData(key, []);
});

afterEach(() => {
  queryClient.clear();
  vi.unstubAllGlobals();
});

const expectReloaded = () =>
  expect(
    loaded.map((key) => queryClient.getQueryState(key)?.isInvalidated),
  ).toEqual([true, true]);

test.each([200, 409, 502])(
  "adding a result to a note reloads the notes after a %i",
  async (status) => {
    vi.mocked(fetch).mockResolvedValue(new Response("{}", { status }));

    await queryClient
      .getMutationCache()
      .build(queryClient, addToNoteMutationOptions)
      .execute({ name: "modulo-hits", run: "run_12", note: "K8s/Pods.md" })
      .catch(() => undefined);

    expect(fetch).toHaveBeenLastCalledWith(
      expect.stringMatching(/\/api\/experiments\/modulo-hits\/note$/),
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ run: "run_12", note: "K8s/Pods.md" }),
      }),
    );
    expectReloaded();
  },
);

test("undoing it names the result and its note and reloads the same", async () => {
  vi.mocked(fetch).mockResolvedValue(new Response("{}"));

  await queryClient
    .getMutationCache()
    .build(queryClient, undoAddToNoteMutationOptions)
    .execute({ name: "modulo-hits", run: "run_12", note: "K8s/Pods & ü.md" });

  expect(fetch).toHaveBeenLastCalledWith(
    expect.stringMatching(
      /\/api\/experiments\/modulo-hits\/note\?run=run_12&note=K8s%2FPods%20%26%20%C3%BC\.md$/,
    ),
    expect.objectContaining({ method: "DELETE" }),
  );
  expectReloaded();
});
