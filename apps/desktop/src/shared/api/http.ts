import { fetch, type ClientOptions } from "@tauri-apps/plugin-http";
import { ZUMI_API_URL } from "@/shared/config";
import { queryClient } from "./queryClient";
import { currentSession, sessionQueryOptions } from "./session";

export class HttpError extends Error {
  constructor(readonly status: number) {
    super(`The Zumi API answered ${status}`);
  }
}

async function request(
  path: string,
  init: RequestInit & ClientOptions = {},
): Promise<Response> {
  const { accessToken } = await currentSession();
  const response = await fetch(`${ZUMI_API_URL}${path}`, {
    ...init,
    headers: {
      Accept: "application/json",
      Authorization: `Bearer ${accessToken}`,
      ...(init.body ? { "Content-Type": "application/json" } : {}),
    },
  });
  if (response.status === 401)
    void queryClient.invalidateQueries({
      queryKey: sessionQueryOptions.queryKey,
    });
  if (response.status >= 400) throw new HttpError(response.status);
  return response;
}

export const http = {
  get: async <T>(path: string, signal?: AbortSignal) =>
    (await request(path, { signal })).json() as Promise<T>,
  post: async <T>(path: string, body: unknown) =>
    (
      await request(path, { method: "POST", body: JSON.stringify(body) })
    ).json() as Promise<T>,
  delete: async <T>(path: string) =>
    (await request(path, { method: "DELETE" })).json() as Promise<T>,
  file: async (path: string, signal: AbortSignal) => {
    const response = await request(path, { signal });
    return new Blob([await response.arrayBuffer()], {
      type: response.headers.get("Content-Type") ?? "",
    });
  },
  redirect: async (path: string) =>
    (await request(path, { maxRedirections: 0 })).headers.get("Location"),
};
