import { fetch } from "@tauri-apps/plugin-http";
import { ZUMI_API_URL } from "@/shared/config";
import { queryClient } from "./queryClient";
import { currentSession, sessionQueryOptions } from "./session";

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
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
  if (!response.ok) throw new Error(`The Zumi API answered ${response.status}`);
  return response.json() as Promise<T>;
}

export const http = {
  get: <T>(path: string, signal?: AbortSignal) => request<T>(path, { signal }),
  post: <T>(path: string, body: unknown) =>
    request<T>(path, { method: "POST", body: JSON.stringify(body) }),
};
