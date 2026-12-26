import { useMutationState, useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { itemsQueryOptions } from "@/features/marketplace";
import {
  applyChange,
  changeCapabilityMutationOptions,
  preferencesQueryOptions,
  type CapabilityChange,
} from "@/shared/api/preferences";
import { CORE, isInstalled, type Capability } from "../lib/capabilities";

function useSwitches() {
  const preferences = useQuery(preferencesQueryOptions);
  const changes = useMutationState({
    filters: { mutationKey: changeCapabilityMutationOptions.mutationKey },
    select: ({ state }) => ({
      ...(state.variables as CapabilityChange),
      status: state.status,
    }),
  });
  return {
    preferences,
    changes,
    off:
      preferences.data &&
      changes
        .filter(({ status }) => status === "pending")
        .reduce(applyChange, preferences.data.capabilitiesOff),
  };
}

export const useResearchOn = () => !useSwitches().off?.includes("research");

export function useCapabilities() {
  const { t } = useTranslation();
  const { preferences, changes, off } = useSwitches();
  const items = useQuery(itemsQueryOptions);
  const missing = [preferences, items].filter(({ data }) => !data);
  const failed = missing.some(({ isError }) => isError);

  const listed: Omit<Capability, "on" | "saveFailed">[] = [
    ...CORE.map(({ id, path }) => ({
      id,
      path,
      kind: "core" as const,
      name: t(`capabilities.core.${id}.name`),
      description: t(`capabilities.core.${id}.description`),
      whenOff: t(`capabilities.core.${id}.off`),
    })),
    ...(items.data ?? [])
      .filter(isInstalled)
      .map(({ id, kind, name, description }) => ({
        id,
        kind,
        name,
        description,
        whenOff: t("capabilities.installedOff"),
      })),
  ];

  return {
    capabilities: off
      ? listed.map((capability): Capability => ({
          ...capability,
          on: !off.includes(capability.id),
          saveFailed:
            changes.findLast(({ id }) => id === capability.id)?.status ===
            "error",
        }))
      : [],
    isLoading: missing.length > 0 && !failed,
    isError: failed,
    retry: () => missing.forEach(({ refetch }) => void refetch()),
  };
}
