import { queryOptions } from "@tanstack/react-query";
import { invoke } from "@tauri-apps/api/core";
import { jwtDecode } from "jwt-decode";
import { queryClient } from "./queryClient";

export interface AccessToken {
  accessToken: string;
  expiresIn: number;
}

export interface Session {
  accessToken: string;
  expiresAt: number;
}

export type AuthErrorCode =
  | "cancelled"
  | "timed_out"
  | "refused"
  | "browser"
  | "unavailable"
  | "keychain";

export const RENEW_BEFORE_MS = 60_000;

export const toSession = (token: AccessToken): Session => ({
  accessToken: token.accessToken,
  expiresAt: Date.now() + token.expiresIn * 1000,
});

export const userIdOf = ({ accessToken }: Session) =>
  jwtDecode(accessToken).sub;

export const sessionQueryOptions = queryOptions<Session | null, AuthErrorCode>({
  queryKey: ["session"],
  queryFn: async () => {
    const token = await invoke<AccessToken | null>("access_token");
    return token && toSession(token);
  },
  staleTime: ({ state }) =>
    state.data
      ? state.data.expiresAt - RENEW_BEFORE_MS - state.dataUpdatedAt
      : Infinity,
  gcTime: Infinity,
});

export async function currentSession() {
  const session = await queryClient.fetchQuery(sessionQueryOptions);
  if (!session) throw new Error("The user is signed out");
  return session;
}
