import { useMutation, useQuery } from "@tanstack/react-query";
import { sessionQueryOptions } from "@/shared/api/session";
import {
  cancelSignInMutationOptions,
  signInMutationOptions,
  signOutMutationOptions,
} from "../queries/auth";

export function useSession() {
  return useQuery(sessionQueryOptions);
}

export function useSignIn() {
  return useMutation(signInMutationOptions);
}

export function useCancelSignIn() {
  return useMutation(cancelSignInMutationOptions);
}

export function useSignOut() {
  return useMutation(signOutMutationOptions);
}
