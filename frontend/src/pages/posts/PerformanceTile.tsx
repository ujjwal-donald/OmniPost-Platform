/** How a published post is doing, per account. Shown only when the plan has performance numbers. */
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";

import { InlineLoadError, TileTitle } from "@/components/common";
import { Tile } from "@/components/Tile";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { formatDateTime, platformName } from "@/lib/format";
import { NUMBER_LABELS, shown, whyNoNumbers, type PlacementNumbers } from "@/lib/numbers";
import { featureEnabled, useFeatures } from "@/lib/queries";

export function PerformanceTile({ postId }: { postId: string }) {
  const on = featureEnabled(useFeatures().data, "post_analytics") === true;
  const q = useQuery({
    queryKey: ["post-metrics", postId],
    queryFn: () => api<PlacementNumbers[]>(`/posts/${postId}/metrics`),
    enabled: on,
  });
  if (!on || q.data?.length === 0) return null;
  return (
    <Tile aria-labelledby="perf-h">
      <TileTitle id="perf-h">Performance</TileTitle>
      {q.isError ? (
        <InlineLoadError what="the numbers" onRetry={() => void q.refetch()} />
      ) : !q.data ? (
        <Skeleton className="h-24" />
      ) : (
        <ul className="m-0 flex flex-col gap-4 p-0">
          {q.data.map((p) => (
            <li key={p.job_id} className="flex list-none flex-col gap-2 border-b pb-4 last:border-b-0 last:pb-0">
              <span className="font-medium">
                {platformName(p.platform)}
                {p.account_name ? ` · ${p.account_name}` : ""}
              </span>
              {p.numbers ? (
                <>
                  <dl className="m-0 grid grid-cols-3 gap-x-4 gap-y-3 sm:grid-cols-4">
                    {NUMBER_LABELS.filter(([key]) => p.numbers![key] != null).map(([key, label]) => (
                      <div key={key} className="flex flex-col">
                        <dt className="order-2 text-xs text-muted-foreground">{label}</dt>
                        <dd className="order-1 m-0 text-lg font-semibold">{shown(p.numbers![key])}</dd>
                      </div>
                    ))}
                  </dl>
                  <span className="text-xs text-muted-foreground">As of {formatDateTime(p.numbers.fetched_at)}</span>
                </>
              ) : (
                <span className="text-[13px] text-muted-foreground">
                  {whyNoNumbers(p.state, platformName(p.platform))}{" "}
                  {p.state === "reconnect" && <Link to="/accounts" className="font-semibold text-accent-foreground">Open Social accounts</Link>}
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
    </Tile>
  );
}
