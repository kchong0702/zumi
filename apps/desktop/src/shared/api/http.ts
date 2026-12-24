import { fetch, type ClientOptions } from "@tauri-apps/plugin-http";
import { ZUMI_API_URL } from "@/shared/config";
import { queryClient } from "./queryClient";
import { currentSession, sessionQueryOptions } from "./session";

export class HttpError extends Error {
  constructor(
    readonly status: number,
    readonly code?: string,
  ) {
    super(`The Zumi API answered ${status}`);
  }
}

async function request(
  path: string,
  init: RequestInit & ClientOptions & { headers?: Record<string, string> } = {},
): Promise<Response> {
  const { accessToken } = await currentSession();
  const response = await fetch(`${ZUMI_API_URL}${path}`, {
    ...init,
    headers: {
      Accept: "application/json",
      Authorization: `Bearer ${accessToken}`,
      ...(init.body ? { "Content-Type": "application/json" } : {}),
      ...init.headers,
    },
  });
  if (response.status === 401)
    void queryClient.invalidateQueries({
      queryKey: sessionQueryOptions.queryKey,
    });
  if (response.status >= 400) {
    const problem: { code?: string } | null = await response
      .json()
      .catch(() => null);
    throw new HttpError(response.status, problem?.code);
  }
  return response;
}

export const http = {
  get: async <T>(
    path: string,
    signal?: AbortSignal,
    headers?: Record<string, string>,
  ) => (await request(path, { signal, headers })).json() as Promise<T>,
  post: async <T>(path: string, body: unknown) =>
    (
      await request(path, { method: "POST", body: JSON.stringify(body) })
    ).json() as Promise<T>,
  upload: async <T>(path: string, file: Blob) =>
    (
      await request(path, {
        method: "POST",
        body: file,
        headers: { "Content-Type": file.type || "application/octet-stream" },
      })
    ).json() as Promise<T>,
  put: async <T>(path: string, body: unknown) =>
    (
      await request(path, { method: "PUT", body: JSON.stringify(body) })
    ).json() as Promise<T>,
  patch: async <T>(path: string, body: unknown) =>
    (
      await request(path, { method: "PATCH", body: JSON.stringify(body) })
    ).json() as Promise<T>,
  stream: async (path: string, signal: AbortSignal) => {
    const { body } = await request(path, { method: "POST", signal });
    if (!body) throw new Error("The Zumi API sent no stream");
    return body;
  },
  delete: async <T>(path: string) =>
    (await request(path, { method: "DELETE" })).json() as Promise<T>,
  file: async (path: string, signal: AbortSignal, method = "GET") => {
    const response = await request(path, { method, signal });
    return new Blob([await response.arrayBuffer()], {
      type: response.headers.get("Content-Type") ?? "",
    });
  },
  redirect: async (path: string) =>
    (await request(path, { maxRedirections: 0 })).headers.get("Location"),
};
