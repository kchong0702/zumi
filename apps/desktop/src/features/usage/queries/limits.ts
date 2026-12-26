import { mutationOptions } from "@tanstack/react-query";
import {
  preferencesQueryOptions,
  savePreferences,
  type Preferences,
} from "@/shared/api/preferences";

export type Limits = Pick<Preferences, "runLimit" | "dailyLimit">;

export const saveLimitsMutationOptions = mutationOptions({
  scope: { id: "preferences" },
  mutationFn: ({ runLimit, dailyLimit }: Limits) =>
    savePreferences({ runLimit, dailyLimit }),
  onSuccess: (preferences, _limits, _result, { client }) =>
    client.setQueryData(preferencesQueryOptions.queryKey, preferences),
});
