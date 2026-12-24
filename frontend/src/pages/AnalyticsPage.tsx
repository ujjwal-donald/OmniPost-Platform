/**
 * Analytics: how the posts of the last 7, 30 or 90 days did. Follows the brand
 * chosen in the menu. One measure per chart, one colour, the value on every bar;
 * whatever a network doesn't report is a dash and is said in words, never a zero.
 */
import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router";

import { EmptyState, LoadError, NotInPlan, PageHeader, TileTitle } from "@/components/common";
import { BentoGrid, Tile } from "@/components/Tile";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { formatDate, platformName, viewerTimeZone } from "@/lib/format";
import { shown, type Analytics } from "@/lib/numbers";
import { featureEnabled, useFeatures } from "@/lib/queries";
import { cn } from "@/lib/utils";
import { ALL_BRANDS, useWorkspace } from "@/lib/workspace";

const PERIODS = [7, 30, 90] as const;
const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
/** Fewer posts than this say nothing about which day works. */
const ENOUGH_FOR_WEEKDAYS = 5;
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

export function AnalyticsPage() {
  const { workspace, brandId, brandName } = useWorkspace();
  const [params, setParams] = useSearchParams();
  const asked = Number(params.get("days"));
  const days = PERIODS.find((d) => d === asked) ?? 30;
  const on = featureEnabled(useFeatures().data, "post_analytics");
  const tz = viewerTimeZone();
  const brand = brandId === ALL_BRANDS ? undefined : brandId;
  const q = useQuery({
    queryKey: ["analytics", workspace?.id, brand, days, tz],
    queryFn: () => api<Analytics>(`/workspaces/${workspace!.id}/analytics`, { query: { days, tz, brand_id: brand } }),
    enabled: !!workspace && on === true,
  });

  return (
    <BentoGrid>
      <div className="md:col-span-12">
        <PageHeader
          title="Analytics"
          accent={brand ? brandName(brand) : "All brands"}
          eyebrow="How the posts published in this period are doing"
          actions={
            on && (
              <div role="group" aria-label="Period" className="flex items-center gap-1 rounded-xl border bg-background p-1">
                {PERIODS.map((d) => (
                  <button
                    key={d}
                    type="button"
                    aria-pressed={d === days}
                    onClick={() => setParams(d === 30 ? {} : { days: String(d) }, { replace: true })}
                    className={cn(
                      "h-8 rounded-lg px-3 text-sm transition-colors duration-150",
                      d === days ? "bg-surface-active font-semibold text-foreground" : "text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {d} days
                  </button>
                ))}
              </div>
            )
          }
        />
      </div>
      {on === false ? (
        <div className="md:col-span-12"><NotInPlan what="Analytics" /></div>
      ) : q.isError ? (
        <div className="md:col-span-12"><LoadError what="the numbers" onRetry={() => void q.refetch()} /></div>
      ) : !q.data ? (
        <Skeleton className="h-80 md:col-span-12" />
      ) : q.data.posts === 0 ? (
        <div className="md:col-span-12">
          <EmptyState title="No posts in this period">Nothing was published in the last {days} days. Choose a longer period, or publish a post.</EmptyState>
        </div>
      ) : (
        <Results data={q.data} />
      )}
    </BentoGrid>
  );
}

function Results({ data }: { data: Analytics }) {
  const { totals, channels, weekdays, top_posts: top } = data;
  const missing = channels.filter((c) => c.measured === 0).map((c) => platformName(c.platform));
  const withNumbers = weekdays.reduce((n, d) => n + d.posts, 0);
  return (
    <>
      {data.reconnect.length > 0 && (
        <Tile tone="warning" className="md:col-span-12">
          <p className="m-0 text-sm">
            <strong>{data.reconnect.join(", ")}</strong> must be connected again before we can read new numbers.{" "}
            <Link to="/accounts" className="font-semibold underline underline-offset-4">Open Social accounts</Link>
          </p>
        </Tile>
      )}

      <Tile aria-labelledby="sum-h" className="gap-4 md:col-span-12">
        <TileTitle id="sum-h">Last {data.days} days</TileTitle>
        <dl className="m-0 grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-5">
          <Total label="Posts published" value={data.posts} />
          <Total label="Views" value={totals.views} />
          <Total label="Likes" value={totals.likes} />
          <Total label="Comments" value={totals.comments} />
          <Total label="Shares" value={totals.shares} />
        </dl>
        <p className="m-0 text-[13px] text-muted-foreground">
          {totals.measured === totals.placements
            ? "Every post in this period has numbers."
            : `We have numbers for ${totals.measured} of the ${plural(totals.placements, "time")} a post was sent to an account.`}
          {missing.length > 0 && ` None yet from ${missing.join(" or ")}.`} The networks can take up to two days to update them.
        </p>
      </Tile>

      <Tile aria-labelledby="ch-h" className="gap-4 md:col-span-6">
        <TileTitle id="ch-h">Views by network</TileTitle>
        <Bars rows={channels.map((c) => ({ key: c.platform, label: platformName(c.platform), value: c.views ?? null, note: plural(c.placements, "post") }))} />
      </Tile>

      <Tile aria-labelledby="wd-h" className="gap-4 md:col-span-6">
        <TileTitle id="wd-h">Average views by weekday</TileTitle>
        {withNumbers < ENOUGH_FOR_WEEKDAYS ? (
          <p className="m-0 text-sm text-muted-foreground">
            This needs at least {ENOUGH_FOR_WEEKDAYS} posts with numbers. There {withNumbers === 1 ? "is" : "are"} {withNumbers} in this period.
          </p>
        ) : (
          <Bars
            rows={WEEKDAYS.map((label, i) => {
              const d = weekdays.find((w) => w.weekday === i);
              return { key: label, label, value: d?.average_views ?? null, note: d ? plural(d.posts, "post") : "no posts" };
            })}
          />
        )}
      </Tile>

      <Tile aria-labelledby="top-h" className="gap-2 md:col-span-12">
        <TileTitle id="top-h">Most viewed posts</TileTitle>
        {top.length === 0 ? (
          <p className="m-0 text-sm text-muted-foreground">No numbers yet. The first ones arrive one to two hours after posting.</p>
        ) : (
          <ol className="m-0 flex flex-col p-0">
            {top.map((p) => (
              <li key={p.post_id} className="flex list-none flex-wrap items-center gap-x-6 gap-y-1 border-t py-3 first:border-t-0">
                <div className="flex min-w-0 flex-1 basis-56 flex-col">
                  <Link to={`/posts/${p.post_id}`} className="truncate font-semibold text-foreground">{p.title || "Untitled post"}</Link>
                  <span className="truncate text-[13px] text-muted-foreground">
                    {p.brand_name} · {formatDate(p.published_at)} · {p.platforms.map(platformName).join(", ")}
                  </span>
                </div>
                <span className="text-sm"><strong className="text-base">{shown(p.views)}</strong> {p.views === 1 ? "view" : "views"}</span>
                <span className="text-sm text-muted-foreground">{shown(p.interactions)} {p.interactions === 1 ? "reaction" : "reactions"}</span>
              </li>
            ))}
          </ol>
        )}
        {top.length > 0 && <p className="m-0 text-xs text-muted-foreground">Reactions are likes, comments, shares and saves together.</p>}
      </Tile>
    </>
  );
}

function Total({ label, value }: { label: string; value: number | null | undefined }) {
  return (
    <div className="flex flex-col rounded-[12px] bg-muted px-4 py-3">
      <dt className="order-2 text-[13px] text-muted-foreground">{label}</dt>
      <dd className="order-1 m-0 font-display text-[26px] leading-tight font-medium">{shown(value)}</dd>
    </div>
  );
}

type BarRow = { key: string; label: string; value: number | null; note: string };

/** Horizontal bars from one baseline, each with its value written beside it. */
function Bars({ rows }: { rows: BarRow[] }) {
  const max = Math.max(1, ...rows.map((r) => r.value ?? 0));
  return (
    <ul className="m-0 flex flex-col gap-3 p-0">
      {rows.map((r) => (
        <li key={r.key} title={`${r.label}: ${r.value == null ? "no numbers" : shown(r.value)} · ${r.note}`} className="group grid list-none grid-cols-[88px_1fr_auto] items-center gap-3 text-sm">
          <span className="truncate">{r.label}</span>
          <span aria-hidden="true" className="h-3.5">
            {r.value != null && (
              <span className="block h-full min-w-[3px] rounded-r-[4px] bg-primary transition-opacity group-hover:opacity-80" style={{ width: `${(100 * r.value) / max}%` }} />
            )}
          </span>
          <span className="min-w-24 text-right">
            <strong>{shown(r.value)}</strong> <span className="text-xs text-muted-foreground">{r.note}</span>
          </span>
        </li>
      ))}
    </ul>
  );
}
