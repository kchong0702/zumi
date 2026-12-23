import { mutationOptions } from "@tanstack/react-query";
import {
  sessionQueryOptions,
  toSession,
  type AccessToken,
  type AuthErrorCode,
} from "@/shared/api/session";
import { cancelSignIn, signIn, signOut } from "../api/auth";

export const signInMutationOptions = mutationOptions<
  AccessToken,
  AuthErrorCode
>({
  mutationFn: signIn,
  onSuccess: (token, _variables, _result, { client }) => {
    client.removeQueries({ type: "inactive" });
    client.setQueryData(sessionQueryOptions.queryKey, toSession(token));
  },
});

export const cancelSignInMutationOptions = mutationOptions({
  mutationFn: cancelSignIn,
});

export const signOutMutationOptions = mutationOptions<void, AuthErrorCode>({
  mutationFn: signOut,
  onSuccess: (_data, _variables, _result, { client }) => {
    client.setQueryData(sessionQueryOptions.queryKey, null);
  },
});
