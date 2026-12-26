import { mutationOptions, queryOptions } from "@tanstack/react-query";
import { http } from "./http";

export type ApprovalMode = "ask" | "auto" | "always_approve";

export interface Preferences {
  followUp: "queue" | "steer";
  approvals: ApprovalMode;
  capabilitiesOff: string[];
  runLimit: number;
  dailyLimit: number;
}

export interface CapabilityChange {
  id: string;
  on: boolean;
}

export const savePreferences = (preferences: Partial<Preferences>) =>
  http.put<Preferences>("/api/preferences", preferences);

export const preferencesQueryOptions = queryOptions({
  queryKey: ["preferences"],
  queryFn: ({ signal }) => http.get<Preferences>("/api/preferences", signal),
});

export const applyChange = (off: string[], { id, on }: CapabilityChange) => {
  const others = off.filter((other) => other !== id);
  return on ? others : [...others, id];
};

export const changeCapabilityMutationOptions = mutationOptions({
  mutationKey: ["capabilities"],
  scope: { id: "preferences" },
  mutationFn: async (change: CapabilityChange, { client }) => {
    const preferences = await client.fetchQuery({
      ...preferencesQueryOptions,
      staleTime: 0,
    });
    const { capabilitiesOff } = preferences;
    if (capabilitiesOff.includes(change.id) !== change.on) return preferences;
    return savePreferences({
      capabilitiesOff: applyChange(capabilitiesOff, change),
    });
  },
  onSuccess: (preferences, _change, _result, { client }) =>
    client.setQueryData(preferencesQueryOptions.queryKey, preferences),
});
