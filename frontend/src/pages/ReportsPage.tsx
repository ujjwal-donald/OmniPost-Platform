import { useQuery } from "@tanstack/react-query";
import { Printer } from "lucide-react";
import type { ReactNode } from "react";
import { Link, useSearchParams } from "react-router";

import { BrandChoices } from "@/components/BrandPicker";
import { EmptyState, LoadError, NotInPlan, PageHeader } from "@/components/common";
import { SafeImage } from "@/components/SafeImage";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { api, type Schemas } from "@/lib/api";
import { shown } from "@/lib/numbers";
import { formatDate, platformName, timeZoneName, viewerTimeZone } from "@/lib/format";
import { useFeatureOff } from "@/lib/queries";
import { useWorkspace } from "@/lib/workspace";

type Report = Schemas["MonthlyReportResponse"];

const MONTHS_BACK = 12;
const monthName = new Intl.DateTimeFormat("en-IN", { month: "long", year: "numeric", timeZone: "UTC" });
const shortDay = new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short" });

/** "2026-12" → "December 2026" */
function monthLabel(month: string): string {
  return monthName.format(new Date(`${month}-01T00:00:00Z`));
}

/** This month and the ones before it, newest first, on the viewer's calendar. */
function recentMonths(): string[] {
  const now = new Date();
  return Array.from({ length: MONTHS_BACK + 1 }, (_, i) => {
    const d = new Date(now.getFullYear(), now.getMonth() - i, 1);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
  });
}

function describeWait(minutes: number): string {
  if (minutes < 1) return "Under 1 min";
  if (Math.round(minutes) < 60) return `${Math.round(minutes)} min`;
  const hours = +(minutes / 60).toFixed(1);
  if (hours < 48) return `${hours} ${hours === 1 ? "hour" : "hours"}`;
  return `${+(minutes / 1440).toFixed(1)} days`;
}

const count = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

export function ReportsPage() {
  const { workspace, brands, brandId, setBrandId, brandsError, retryBrands } = useWorkspace();
  const [params, setParams] = useSearchParams();
  const off = useFeatureOff("branded_reports");
  const months = recentMonths();
  const asked = params.get("month");
  // The last finished month is the one people send to a client.
  const month = asked && months.includes(asked) ? asked : months[1]!;
  const brand = brands.find((b) => b.id === brandId) ?? (brands.length === 1 ? brands[0] : undefined);
  const tz = viewerTimeZone();

  const report = useQuery({
    queryKey: ["report", brand?.id, month, tz],
    queryFn: () => api<Report>(`/brands/${brand!.id}/report`, { query: { month, tz } }),
    enabled: !!brand && !off,
  });

  return (
    <main className="mx-auto flex max-w-[960px] flex-col gap-5 px-4 pt-5 pb-10 sm:px-7">
      <PageHeader eyebrow="What went out for a brand in a month, ready to send to the client" title="Monthly report" />
      {off ? (
        <NotInPlan what="The monthly report" />
      ) : brandsError ? (
        <LoadError what="your brands" onRetry={retryBrands} />
      ) : !workspace || brands.length === 0 ? (
        <EmptyState title="No brands yet">
          Reports are made per brand. <Link to="/brands" className="font-semibold text-foreground underline underline-offset-4">Add a brand</Link> first.
        </EmptyState>
      ) : !brand ? (
        <section aria-labelledby="pick-h" className="flex max-w-lg flex-col gap-3">
          <h2 id="pick-h" className="m-0 text-base font-semibold">Which brand is the report for?</h2>
          <BrandChoices onPick={(b) => setBrandId(b.id)} />
        </section>
      ) : (
        <>
          <div className="flex flex-wrap items-end gap-3">
            {brands.length > 1 && (
              <div className="flex min-w-0 flex-col gap-1.5">
                <Label htmlFor="report-brand">Brand</Label>
                <Select value={brand.id} onValueChange={setBrandId}>
                  <SelectTrigger id="report-brand" className="w-56 max-w-full"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    {brands.map((b) => <SelectItem key={b.id} value={b.id}>{b.name}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
            )}
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="report-month">Month</Label>
              <Select value={month} onValueChange={(m) => setParams({ month: m }, { replace: true })}>
                <SelectTrigger id="report-month" className="w-48"><SelectValue /></SelectTrigger>
                <SelectContent>
                  {months.map((m) => <SelectItem key={m} value={m}>{monthLabel(m)}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            <Button className="btn-depth sm:ml-auto" disabled={!report.data} onClick={() => window.print()}>
              <Printer aria-hidden="true" /> Print or save as PDF
            </Button>
          </div>
          {report.data && !report.data.agency_logo_url && (
            <p className="m-0 text-[13px] text-muted-foreground">
              Your logo goes at the top of the report. An owner or manager can add it in{" "}
              <Link to="/settings" className="font-semibold text-foreground underline underline-offset-4">Settings</Link>.
            </p>
          )}
          {report.isError ? (
            <LoadError what="the report" onRetry={() => void report.refetch()} />
          ) : report.data ? (
            <ReportSheet report={report.data} />
          ) : (
            <Skeleton className="h-[640px]" />
          )}
        </>
      )}
    </main>
  );
}

function Figure({ value, label, note }: { value: ReactNode; label: string; note?: string }) {
  return (
    <div className="flex flex-col border-t-2 border-[#141a29] pt-3">
      <dt className="order-2 mt-1 text-sm font-medium text-[#141a29]">{label}</dt>
      <dd className="order-1 m-0 font-serif text-[32px] leading-none text-[#141a29]">{value}</dd>
      {note && <dd className="order-3 m-0 mt-0.5 text-xs leading-5 text-[#4b5565]">{note}</dd>}
    </div>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mt-10 print:mt-7">
      <h3 className="m-0 mb-3 font-serif text-2xl font-normal text-[#141a29] [break-after:avoid]">{title}</h3>
      {children}
    </section>
  );
}

/** The report itself: always dark ink on paper, on screen and in print. */
function ReportSheet({ report }: { report: Report }) {
  const { approvals, publishing } = report;
  const month = monthLabel(report.month);
  const change = report.posts_published - report.previous_posts_published;
  const compared =
    change === 0 ? "Same as the month before" : `${Math.abs(change)} ${change > 0 ? "more" : "fewer"} than the month before`;
  const decided = approvals.approved + approvals.changes_requested > 0;
  const attempts = publishing.sent + publishing.failed + publishing.needs_review;

  return (
    <article aria-label={`${report.brand_name}, ${month}`} className="cert-print rounded-2xl border border-[#e5e2da] bg-[#fbfaf6] px-5 py-8 text-[#1a2030] sm:px-10 sm:py-10 print:rounded-none print:border-0 print:p-0">
      <header className="flex items-start justify-between gap-6">
        <SafeImage
          src={report.agency_logo_url}
          alt={report.agency_name}
          className="max-h-14 max-w-[45%] object-contain object-left sm:max-w-[200px]"
          fallback={<span className="text-lg font-semibold text-[#141a29]">{report.agency_name}</span>}
        />
        <div className="flex min-w-0 items-center gap-3 text-right">
          <div className="min-w-0 text-xs leading-5 break-words text-[#4b5565]">
            Prepared for
            <span className="block text-sm font-semibold text-[#141a29]">{report.brand_name}</span>
          </div>
          <SafeImage src={report.brand_logo_url} alt="" className="size-12 flex-none rounded-lg object-contain" />
        </div>
      </header>

      <h2 className="m-0 mt-10 font-serif text-4xl leading-tight font-normal text-[#141a29] sm:text-[44px]">{month}</h2>
      <p className="m-0 mt-1 text-sm text-[#4b5565]">Social media report</p>
      {!report.month_finished && (
        <p className="m-0 mt-4 rounded-lg border border-[#e8c98a] bg-[#fdf3dc] px-4 py-2.5 text-sm text-[#7a4a00]">
          This month isn’t over. The numbers are up to {formatDate(report.generated_at)}.
        </p>
      )}

      <dl className="m-0 mt-8 grid grid-cols-2 gap-x-6 gap-y-7 sm:grid-cols-4 print:grid-cols-4">
        <Figure value={report.posts_published} label="Posts published" note={compared} />
        <Figure
          value={approvals.median_approval_minutes == null ? "–" : describeWait(approvals.median_approval_minutes)}
          label="Typical time to approve"
          note={approvals.median_approval_minutes == null ? "No approvals this month" : "Half were faster than this"}
        />
        <Figure
          value={approvals.on_time_percent == null ? "–" : `${approvals.on_time_percent}%`}
          label="Approved in time"
          note={approvals.with_deadline ? `${approvals.on_time} of ${approvals.with_deadline} with a deadline` : "No approvals with a deadline"}
        />
        <Figure
          value={publishing.success_percent == null ? "–" : `${publishing.success_percent}%`}
          label="Sent successfully"
          note={attempts ? `${publishing.sent} of ${attempts} sent to a channel` : "Nothing was sent this month"}
        />
      </dl>

      {report.performance && report.performance.measured > 0 && (
        <Section title="Performance">
          <dl className="m-0 grid grid-cols-2 gap-x-6 gap-y-7 sm:grid-cols-4 print:grid-cols-4">
            <Figure value={shown(report.performance.views)} label="Views" />
            <Figure value={shown(report.performance.likes)} label="Likes" />
            <Figure value={shown(report.performance.comments)} label="Comments" />
            <Figure value={shown(report.performance.shares)} label="Shares" />
          </dl>
          <p className="m-0 mt-4 max-w-[62ch] text-xs leading-5 text-[#4b5565]">
            As the networks last reported them, up to 30 days after each post.
            {report.performance.measured < report.performance.placements &&
              ` ${report.performance.measured} of ${count(report.performance.placements, "send")} to a channel ${report.performance.measured === 1 ? "has" : "have"} numbers; the others are not counted.`}
          </p>
        </Section>
      )}

      <Section title="Published posts">
        {report.posts.length === 0 ? (
          <p className="m-0 text-sm text-[#4b5565]">No posts were published in {month}.</p>
        ) : (
          <>
            <p className="m-0 mb-2 text-sm text-[#4b5565]">
              {report.channels.map((c) => `${platformName(c.platform)}: ${count(c.posts, "post")}`).join(" · ")}
            </p>
            <ul className="m-0 p-0">
              {report.posts.map((p) => <PostRow key={p.post_id} post={p} />)}
            </ul>
          </>
        )}
      </Section>

      <Section title="Approvals">
        <p className="m-0 max-w-[62ch] text-sm leading-6">
          {decided
            ? `${count(approvals.approved, "approval")} (${approvals.approved_by_client} by the client, ${approvals.approved - approvals.approved_by_client} by the team). ${approvals.changes_requested ? `Changes were asked for ${count(approvals.changes_requested, "time")}.` : "No changes were asked for."}`
            : `No approval decisions were made in ${month}.`}
        </p>
      </Section>

      {(publishing.failed > 0 || publishing.needs_review > 0) && (
        <Section title="Publishing problems">
          <p className="m-0 max-w-[62ch] text-sm leading-6">
            {[
              publishing.failed > 0 && `${count(publishing.failed, "send")} to a channel did not go through.`,
              publishing.needs_review > 0 && `${count(publishing.needs_review, "send")} could not be confirmed and must be checked on the channel.`,
            ].filter(Boolean).join(" ")}
          </p>
        </Section>
      )}

      <footer className="mt-10 border-t border-[#e5e2da] pt-4 text-xs leading-5 text-[#4b5565]">
        Prepared by {report.agency_name} on {formatDate(report.generated_at)}. Dates are in {timeZoneName(report.timezone)}.
      </footer>
    </article>
  );
}

function PostRow({ post }: { post: Report["posts"][number] }) {
  return (
    <li className="flex list-none gap-4 border-t border-[#e5e2da] py-3.5 [break-inside:avoid]">
      <time dateTime={post.published_at} className="w-14 flex-none text-sm text-[#4b5565]">
        {shortDay.format(new Date(post.published_at))}
      </time>
      <div className="min-w-0 flex-1">
        <p className="m-0 text-sm font-semibold break-words text-[#141a29]">{post.title || "Untitled post"}</p>
        <p className="m-0 mt-0.5 line-clamp-2 text-sm leading-5 break-words text-[#4b5565]">{post.caption}</p>
        <p className="m-0 mt-1 flex flex-wrap gap-x-4 text-xs leading-5">
          {post.channels.map((c, i) => {
            const name = `${platformName(c.platform)}${c.account_name ? `, ${c.account_name}` : ""}`;
            const views = c.numbers?.views == null ? "" : ` (${count(c.numbers.views, "view").replace(/^\d+/, shown(c.numbers.views))})`;
            return c.url ? (
              <a key={i} href={c.url} target="_blank" rel="noopener noreferrer" className="break-words text-[#3730a3] underline underline-offset-2">
                {name}
                {views}
              </a>
            ) : (
              <span key={i} className="break-words">{name}{views}</span>
            );
          })}
        </p>
      </div>
      <SafeImage src={post.image_url} alt="" className="size-16 flex-none rounded-md object-cover" />
    </li>
  );
}
