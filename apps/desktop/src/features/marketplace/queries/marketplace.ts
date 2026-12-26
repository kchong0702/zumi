import {
  mutationOptions,
  queryOptions,
  type QueryClient,
} from "@tanstack/react-query";
import { changeCapabilityMutationOptions } from "@/shared/api/preferences";
import {
  addItem,
  cancelConnection,
  fetchConsentPage,
  fetchItems,
  finishConnection,
  removeItem,
  startConnection,
  type MarketplaceItem,
} from "../api/marketplace";
import { useConnectionStore } from "../state/connectionStore";

export const itemsQueryOptions = queryOptions({
  queryKey: ["marketplace"],
  queryFn: ({ signal }) => fetchItems(signal),
  staleTime: 0,
  refetchOnWindowFocus: "always",
});

export const itemChangeKey = (id: string) => ["marketplace", id];

const reloadItems = (client: QueryClient) =>
  client.invalidateQueries({ queryKey: itemsQueryOptions.queryKey });

async function authorize(id: string) {
  const request = await startConnection();
  const { url } = await fetchConsentPage(id, request).catch(async (error) => {
    await cancelConnection(request.state);
    throw error;
  });
  const { enterBrowser, leaveBrowser } = useConnectionStore.getState();
  enterBrowser(id);
  try {
    return await finishConnection(request.state, url);
  } finally {
    leaveBrowser(id);
  }
}

export const approveItemMutationOptions = (id: string) =>
  mutationOptions({
    mutationKey: itemChangeKey(id),
    mutationFn: async ({ version, provider, status }: MarketplaceItem) =>
      addItem(id, {
        version,
        authorization:
          provider && status !== "update_available"
            ? await authorize(id)
            : undefined,
      }),
    onSettled: (_data, _error, _item, _result, { client }) =>
      reloadItems(client),
  });

export const removeItemMutationOptions = (id: string) =>
  mutationOptions({
    mutationKey: itemChangeKey(id),
    mutationFn: () => removeItem(id),
    onSuccess: (_data, _variables, _result, { client }) =>
      void client
        .getMutationCache()
        .build(client, changeCapabilityMutationOptions)
        .execute({ id, on: true })
        .catch(() => undefined),
    onSettled: (_data, _error, _item, _result, { client }) =>
      reloadItems(client),
  });

export const cancelConnectionMutationOptions = mutationOptions({
  mutationFn: () => cancelConnection(),
});
