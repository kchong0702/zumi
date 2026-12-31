import { useMutation, useMutationState } from "@tanstack/react-query";
import {
  approveItemMutationOptions,
  cancelConnectionMutationOptions,
  itemChangeKey,
  removeItemMutationOptions,
} from "../queries/marketplace";
import { useConnectionStore } from "../state/connectionStore";

export function useItemChange(id: string) {
  const { mutate: approve } = useMutation(approveItemMutationOptions(id));
  const { mutate: remove } = useMutation(removeItemMutationOptions(id));
  const { mutate: cancel } = useMutation(cancelConnectionMutationOptions);
  const latest = useMutationState({
    filters: { mutationKey: itemChangeKey(id) },
    select: ({ state }) => state,
  }).at(-1);
  return {
    approve,
    remove,
    cancel,
    isInBrowser: useConnectionStore(({ inBrowser }) => inBrowser.includes(id)),
    isPending: latest?.status === "pending",
    error: latest?.error ?? null,
  };
}
