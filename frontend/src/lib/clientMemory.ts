/** Client memory: a brand's rules and the changes its client asked for. Plan: docs/client_memory_plan.md. */
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";

import { api, type Schemas } from "./api";
import { formatDate } from "./format";
import { featureEnabled, useFeatures } from "./queries";

export type ClientMemory = Schemas["ClientMemoryResponse"];
export type ClientRule = Schemas["ClientRuleResponse"];
export type ClientComment = Schemas["ClientCommentResponse"];

/** What a rule is made from: a comment in the memory, or the one on the post that is open. */
export type RuleSource = { logId: string; words: string; saidBy: string | null; at: string };

export const RULE_MAX = 200;

/** Everything about one brand's memory, so one call refreshes the panel and the full list. */
export const memoryKey = (brandId?: string) => ["client-memory", brandId] as const;

export function useMemoryOn(): boolean {
  return featureEnabled(useFeatures().data, "client_memory") === true;
}

export function useClientMemory(brandId: string | undefined) {
  const on = useMemoryOn();
  return useQuery({
    queryKey: [...memoryKey(brandId), "panel"],
    queryFn: () => api<ClientMemory>(`/brands/${brandId}/memory`),
    enabled: !!brandId && on,
    // A client may have answered since: ask again each time a post is opened.
    refetchOnMount: "always",
  });
}

export function useClientComments(brandId: string, search: string) {
  return useInfiniteQuery({
    queryKey: [...memoryKey(brandId), "comments", search],
    queryFn: ({ pageParam }) =>
      api<Schemas["ClientCommentListResponse"]>(`/brands/${brandId}/memory/comments`, { query: { page: pageParam, q: search || undefined } }),
    initialPageParam: 1,
    getNextPageParam: (last) => (last.page * last.limit < last.total ? last.page + 1 : undefined),
    placeholderData: (before) => before,
  });
}

export const sourceOf = (c: ClientComment): RuleSource => ({ logId: c.log_id, words: c.words, saidBy: c.said_by ?? null, at: c.created_at });

/** A date without a time is the same day everywhere: read it in the viewer's own zone. */
export const dayLabel = (day: string) => formatDate(`${day}T00:00:00`);

/** "2026-03-12" in the viewer's own zone. */
export const localDay = (d: Date) => d.toLocaleDateString("en-CA");

export const count = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;
