import { invoke } from "@tauri-apps/api/core";
import type { AccessToken } from "@/shared/api/session";

export const signIn = () => invoke<AccessToken>("sign_in");

export const cancelSignIn = () => invoke<void>("cancel_sign_in");

export const signOut = () => invoke<void>("sign_out");
