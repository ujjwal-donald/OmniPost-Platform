/** Data hooks shared across screens. Query keys are listed here so mutations can invalidate them. */
import { useQuery } from "@tanstack/react-query";

import { api, type Post, type PostList, type Schemas, type SocialAccount } from "./api";
import { useAuth } from "./auth";
import { pendingCountKey } from "./start";
import { ALL_BRANDS, useWorkspace } from "./workspace";

export type Member = Schemas["MemberResponse"];
export type Template = Schemas["CaptionTemplateResponse"];
export type TemplateList = Schemas["CaptionTemplateListResponse"];
export type Job = Schemas["JobResponse"];
export type ApprovalLog = Schemas["ApprovalLogResponse"];
export type Validation = Schemas["ValidateResponse"];
export type CalendarPost = Schemas["CalendarPost"];

export const keys = {
  wsPosts: (wsId?: string) => ["ws-posts", wsId] as const,
  post: (id?: string) => ["post", id] as const,
  history: (id?: string) => ["post-history", id] as const,
  jobs: (id?: string) => ["post-jobs", id] as const,
  accounts: (wsId?: string) => ["accounts", wsId] as const,
  members: (wsId?: string) => ["members", wsId] as const,
  brands: (wsId?: string) => ["brands", wsId] as const,
  calendar: (wsId?: string) => ["calendar", wsId] as const,
  workspaces: () => ["workspaces"] as const,
  usage: (wsId?: string) => ["usage", wsId] as const,
};

/** Workspace-wide posts (optionally one status), honouring the brand filter. */
export function useWorkspacePosts(
  opts: { status?: Post["status"]; overdue?: boolean; noDate?: boolean; limit?: number; page?: number; enabled?: boolean } = {},
) {
  const { workspace, brandId } = useWorkspace();
  const { status, overdue = false, noDate = false, limit = 20, page = 1, enabled = true } = opts;
  return useQuery({
    queryKey: [...keys.wsPosts(workspace?.id), brandId, status ?? "all", overdue, noDate, limit, page],
    queryFn: () =>
      api<PostList>(`/workspaces/${workspace!.id}/posts`, {
        query: { status, overdue: overdue || undefined, no_date: noDate || undefined, limit, page, brand_id: brandId === ALL_BRANDS ? undefined : brandId },
      }),
    enabled: !!workspace && enabled,
  });
}

/** How many posts wait for approval: the number in the menu. (First filled by loadStart.) */
export function usePendingCount(): number {
  const { workspace, brandId } = useWorkspace();
  const pending = useQuery({
    queryKey: pendingCountKey(workspace?.id, brandId),
    queryFn: async () =>
      (
        await api<PostList>(`/workspaces/${workspace!.id}/posts`, {
          query: { status: "pending_approval", limit: 1, brand_id: brandId === ALL_BRANDS ? undefined : brandId },
        })
      ).total,
    enabled: !!workspace,
  });
  return pending.data ?? 0;
}

export type Home = Schemas["HomeResponse"];

/** Home's post cards in one request, honouring the brand filter. */
export function useHome() {
  const { workspace, brandId } = useWorkspace();
  return useQuery({
    queryKey: [...keys.wsPosts(workspace?.id), brandId, "home"],
    queryFn: () =>
      api<Home>(`/workspaces/${workspace!.id}/home`, { query: { brand_id: brandId === ALL_BRANDS ? undefined : brandId } }),
    enabled: !!workspace,
  });
}

export function useAccounts() {
  const { workspace } = useWorkspace();
  return useQuery({
    queryKey: keys.accounts(workspace?.id),
    queryFn: () => api<SocialAccount[]>(`/social/workspaces/${workspace!.id}/accounts`),
    enabled: !!workspace,
  });
}

export function useMembers() {
  const { workspace } = useWorkspace();
  return useQuery({
    queryKey: keys.members(workspace?.id),
    queryFn: () => api<Member[]>(`/workspaces/${workspace!.id}/members`),
    enabled: !!workspace,
  });
}

/** The signed-in user's role in the current workspace. */
export function useMyRole(): "owner" | "admin" | "member" | null {
  const { user } = useAuth();
  const members = useMembers();
  const me = members.data?.find((m) => m.user_id === user?.id);
  return (me?.role as "owner" | "admin" | "member" | undefined) ?? null;
}

export type WorkspaceFeatures = Schemas["WorkspaceFeaturesResponse"];

/** What the workspace's plan allows right now (display only — the API enforces it). */
export function useFeatures() {
  const { workspace } = useWorkspace();
  return useQuery({
    queryKey: ["features", workspace?.id],
    queryFn: () => api<WorkspaceFeatures>(`/workspaces/${workspace!.id}/features`),
    enabled: !!workspace,
    staleTime: 60_000,
  });
}

/** The feature that lets a workspace publish to each platform (backend: PLATFORM_FEATURE). */
export const PLATFORM_FEATURE: Record<string, string> = {
  facebook: "facebook_publishing",
  instagram: "instagram_publishing",
  linkedin: "linkedin_publishing",
  x: "x_publishing",
};

/** Can this workspace post to `platform` right now? undefined while unknown. */
export function platformEnabled(features: WorkspaceFeatures | undefined, platform: string): boolean | undefined {
  const key = PLATFORM_FEATURE[platform];
  return key ? featureEnabled(features, key) : true;
}

/** Is a plan feature on for this workspace? undefined while the plan is loading. */
export function featureEnabled(features: WorkspaceFeatures | undefined, key: string): boolean | undefined {
  if (!features) return undefined;
  return features.features.find((f) => f.key === key)?.enabled ?? false;
}

/**
 * True only once the plan is known and `key` is off for this workspace, so
 * nothing disappears and comes back while the plan loads. Display only: the
 * API refuses the action either way (keys: backend app/core/features.py).
 */
export function useFeatureOff(key: string): boolean {
  return featureEnabled(useFeatures().data, key) === false;
}

export type AiAllowance = Schemas["AIAllowance"];

/** Can AI writing be used in this workspace now, and how much of the month is left. */
export function useAiAllowance() {
  const { workspace } = useWorkspace();
  return useQuery({
    queryKey: ["ai-allowance", workspace?.id],
    queryFn: () => api<AiAllowance>(`/workspaces/${workspace!.id}/ai/allowance`),
    enabled: !!workspace,
    staleTime: 60_000,
  });
}

export type AiPeople = Schemas["AIPeopleUsage"];
export type AiPerson = Schemas["AIPersonUsage"];

/** Each team member's AI writing this month and their own limit (owner and managers only). */
export function useAiPeople({ enabled = true }: { enabled?: boolean } = {}) {
  const { workspace } = useWorkspace();
  return useQuery({
    queryKey: ["ai-people", workspace?.id],
    queryFn: () => api<AiPeople>(`/workspaces/${workspace!.id}/ai/people`),
    enabled: !!workspace && enabled,
  });
}

/** Smart Templates, as this workspace's plan allows them (not asked for when they are off). */
export function useTemplates(
  filters: { industry?: string; category?: string; search?: string } = {},
  { enabled = true }: { enabled?: boolean } = {},
) {
  const { workspace } = useWorkspace();
  const off = useFeatureOff("caption_templates");
  return useQuery({
    queryKey: ["templates", workspace?.id, filters],
    queryFn: () => api<TemplateList>("/templates", { query: { ...filters, workspace_id: workspace!.id } }),
    enabled: !!workspace && !off && enabled,
    staleTime: 5 * 60_000,
  });
}
