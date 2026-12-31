import { mutationOptions } from "@tanstack/react-query";
import {
  preferencesQueryOptions,
  savePreferences,
} from "@/shared/api/preferences";

export const saveDailyLimitMutationOptions = mutationOptions({
  scope: { id: "preferences" },
  mutationFn: (dailyLimit: number) => savePreferences({ dailyLimit }),
  onSuccess: (preferences, _limit, _result, { client }) =>
    client.setQueryData(preferencesQueryOptions.queryKey, preferences),
});
