import { queryOptions } from "@tanstack/react-query";
import { http } from "./http";

export interface Topic {
  topic: string;
  level: "new" | "claimed" | "known" | "fading";
}

export const topicsQueryOptions = queryOptions({
  queryKey: ["topics"],
  queryFn: ({ signal }) => http.get<Topic[]>("/api/topics", signal),
  refetchOnWindowFocus: "always",
});
