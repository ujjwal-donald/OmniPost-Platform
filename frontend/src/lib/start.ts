/** Opening the app: one request (GET /start) that fills the cache for the menu, the brand picker and the bell. */
import type { QueryClient } from "@tanstack/react-query";

import { api, type Schemas } from "./api";

export const pendingCountKey = (wsId: string | undefined, brandId: string) => ["ws-posts", wsId, brandId, "pending-count"] as const;

/** Each part goes under the key its own hook uses, so the hook finds it fresh and asks nothing. */
export async function loadStart(cache: QueryClient, lastWorkspaceId: string | null): Promise<true> {
  const start = await api<Schemas["StartResponse"]>("/start", { query: { workspace_id: lastWorkspaceId } });
  const ws = start.open;
  if (ws) {
    cache.setQueryData(["brands", ws.id], ws.brands);
    cache.setQueryData(["members", ws.id], ws.members);
    cache.setQueryData(["accounts", ws.id], ws.accounts);
    cache.setQueryData(["features", ws.id], ws.features);
    cache.setQueryData(["notifications-unread", ws.id], { unread: ws.unread });
    cache.setQueryData(pendingCountKey(ws.id, "all"), ws.pending_approval);
  }
  // Last: this is what lets the screens begin.
  cache.setQueryData(["workspaces"], start.workspaces);
  return true;
}
