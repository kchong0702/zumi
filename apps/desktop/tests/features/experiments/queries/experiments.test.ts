import { mockIPC } from "@tauri-apps/api/mocks";
import { fetch } from "@tauri-apps/plugin-http";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  addToNoteMutationOptions,
  experimentQueryOptions,
  filesQueryOptions,
  runExperimentMutationOptions,
  saveDraftsMutationOptions,
  undoAddToNoteMutationOptions,
} from "@/features/experiments/queries/experiments";
import {
  draftsKey,
  useDraftStore,
} from "@/features/experiments/state/draftStore";
import { notesQueryOptions } from "@/shared/api/notes";
import { queryClient } from "@/shared/api/queryClient";
import { sessionQueryOptions, toSession } from "@/shared/api/session";

vi.mock("@tauri-apps/plugin-http");

const loaded = [
  experimentQueryOptions("other").queryKey,
  notesQueryOptions.queryKey,
  ["note", "K8s/Pods.md"],
];

const name = "modulo-hits";

const tokenOf = (sub: string) => ({
  accessToken: `.${btoa(JSON.stringify({ sub }))}.`,
  expiresIn: 300,
});

beforeEach(() => {
  vi.stubGlobal("window", globalThis);
  mockIPC((command) => {
    if (command === "access_token") return tokenOf("ada");
  });
  for (const key of loaded) queryClient.setQueryData<unknown>(key, []);
  queryClient.setQueryData(filesQueryOptions(name).queryKey, [
    { path: "main.py", sha: "sha-1", content: "print(1)\n" },
  ]);
  queryClient.setQueryData(experimentQueryOptions(name).queryKey, {
    runs: [],
    scriptPath: "main.py",
    output: "",
    edited: false,
    editedFiles: [],
  });
});

afterEach(() => {
  useDraftStore.setState({ experiments: {} });
  queryClient.clear();
  vi.unstubAllGlobals();
});

const file = () =>
  queryClient.getQueryData(filesQueryOptions(name).queryKey)?.[0];

const draft = () =>
  useDraftStore.getState().experiments[draftsKey("ada", name)]?.["main.py"];

const type = (text: string, sha = "sha-1") =>
  useDraftStore
    .getState()
    .setDraft(draftsKey("ada", name), "main.py", { text, sha });

const save = (userId = "ada") =>
  queryClient
    .getMutationCache()
    .build(queryClient, saveDraftsMutationOptions(userId, name))
    .execute();

const run = (onOutput: (output: string) => void) =>
  queryClient
    .getMutationCache()
    .build(queryClient, runExperimentMutationOptions)
    .execute({ name, signal: new AbortController().signal, onOutput });

const expectReloaded = () =>
  expect(
    loaded.map((key) => queryClient.getQueryState(key)?.isInvalidated),
  ).toEqual([true, true, true]);

test.each([200, 409, 502])(
  "adding a result to a note reloads the experiment and the notes after a %i",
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

test("a save sends what was typed over the version it was typed in and marks the code edited", async () => {
  vi.mocked(fetch).mockResolvedValue(new Response('{"sha":"sha-2"}'));
  type("print(2)\n");

  expect(await save()).toBe(true);

  expect(fetch).toHaveBeenLastCalledWith(
    expect.stringMatching(/\/api\/experiments\/modulo-hits\/files\/main\.py$/),
    expect.objectContaining({
      method: "PUT",
      body: JSON.stringify({ content: "print(2)\n", sha: "sha-1" }),
    }),
  );
  expect(file()).toEqual({
    path: "main.py",
    sha: "sha-2",
    content: "print(2)\n",
  });
  expect(draft()).toBeUndefined();
  expect(
    queryClient.getQueryData(experimentQueryOptions(name).queryKey),
  ).toMatchObject({ edited: true, editedFiles: ["main.py"] });
});

test("what is typed while a save goes on is kept for the next one", async () => {
  vi.mocked(fetch).mockImplementation(async () => {
    type("print(3)\n");
    return new Response('{"sha":"sha-2"}');
  });
  type("print(2)\n");

  expect(await save()).toBe(true);

  expect(draft()).toEqual({ text: "print(3)\n", sha: "sha-2" });
});

test("what one user typed is never saved to the next one who signs in", async () => {
  type("ada's code");
  queryClient.setQueryData(
    sessionQueryOptions.queryKey,
    toSession(tokenOf("grace")),
  );
  vi.mocked(fetch).mockClear();

  expect(await save("grace")).toBe(true);
  expect(await save("ada")).toBe(false);

  expect(fetch).not.toHaveBeenCalled();
  expect(draft()).toEqual({
    text: "ada's code",
    sha: "sha-1",
    problem: "failed",
  });
});

test.each([
  ["the file", '[{"path":"other.py","sha":"sha-3","content":""}]', 200],
  ["all the code", "{}", 404],
])(
  "text typed in a file is kept when %s was deleted elsewhere",
  async (_, files, status) => {
    vi.mocked(fetch)
      .mockResolvedValueOnce(new Response("{}", { status: 404 }))
      .mockResolvedValueOnce(new Response(files, { status }));
    type("mine");

    expect(await save()).toBe(false);
    expect(draft()).toEqual({ text: "mine", sha: "sha-1", problem: "deleted" });
  },
);

test("an experiment loading while a save lands is loaded again", async () => {
  const { queryKey } = experimentQueryOptions(name);
  vi.mocked(fetch).mockImplementation(async (_, init) =>
    init?.method === "PUT"
      ? new Response('{"sha":"sha-2"}')
      : new Promise<Response>(() => undefined),
  );
  void queryClient.fetchQuery({
    ...experimentQueryOptions(name),
    staleTime: 0,
  });
  type("print(2)\n");

  await save();

  expect(queryClient.getQueryData(queryKey)).toMatchObject({ edited: true });
  expect(queryClient.getQueryState(queryKey)?.isInvalidated).toBe(true);
  await queryClient.cancelQueries({ queryKey });
});

test("a failed save keeps the text and says so, and trying again saves it", async () => {
  vi.mocked(fetch).mockResolvedValueOnce(new Response("{}", { status: 502 }));
  type("print(2)\n");

  expect(await save()).toBe(false);
  expect(draft()).toEqual({
    text: "print(2)\n",
    sha: "sha-1",
    problem: "failed",
  });

  vi.mocked(fetch).mockResolvedValueOnce(new Response('{"sha":"sha-2"}'));
  expect(await save()).toBe(true);
  expect(draft()).toBeUndefined();
});

test("a newer version is never written over, and both are kept", async () => {
  vi.mocked(fetch)
    .mockResolvedValueOnce(new Response("{}", { status: 409 }))
    .mockResolvedValueOnce(
      new Response('[{"path":"main.py","sha":"sha-9","content":"theirs"}]'),
    );
  type("mine");

  expect(await save()).toBe(false);
  vi.mocked(fetch).mockClear();
  expect(await save()).toBe(false);

  expect(fetch).not.toHaveBeenCalled();
  expect(draft()).toEqual({ text: "mine", sha: "sha-1", problem: "changed" });
  expect(file()).toMatchObject({ sha: "sha-9", content: "theirs" });
});

test("a save that landed but whose answer was lost is no conflict", async () => {
  vi.mocked(fetch)
    .mockResolvedValueOnce(new Response("{}", { status: 409 }))
    .mockResolvedValueOnce(
      new Response('[{"path":"main.py","sha":"sha-2","content":"mine"}]'),
    );
  type("mine");

  expect(await save()).toBe(true);
  expect(draft()).toBeUndefined();
});

const stream = (...events: [string, unknown][]) =>
  new Response(
    events
      .map(
        ([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`,
      )
      .join(": ping\n\n"),
  );

test("a rerun gives its output as it comes and reloads the experiment and the notes", async () => {
  vi.mocked(fetch).mockResolvedValue(
    stream(
      ["started", { name }],
      ["output", { output: "a\n" }],
      ["output", { output: "b\n" }],
      ["finished", { run: "run_13" }],
    ),
  );
  const printed: string[] = [];

  await run((output) => printed.push(output));

  expect(fetch).toHaveBeenLastCalledWith(
    expect.stringMatching(/\/api\/experiments\/modulo-hits\/runs$/),
    expect.objectContaining({
      method: "POST",
      signal: expect.any(AbortSignal),
    }),
  );
  expect(printed).toEqual(["a\n", "b\n"]);
  expectReloaded();
});

test.each([
  [
    stream(["started", {}], ["failed", { code: "result_edited", message: "" }]),
    { code: "result_edited" },
  ],
  [stream(["started", {}]), { code: "lost" }],
  [new Response("{}", { status: 429 }), { status: 429 }],
])("a rerun that fails says why and reloads", async (response, reason) => {
  vi.mocked(fetch).mockResolvedValue(response);

  await expect(run(() => undefined)).rejects.toMatchObject(reason);
  expectReloaded();
});
