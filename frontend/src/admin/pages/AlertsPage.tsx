import { Link, useSearchParams } from "react-router";

import { adminSend, useAdmin, useFeatures, type AdminAlert, type AdminAlertList } from "../api";
import { useSlip } from "../ChangeSlip";
import { Chip, fmtDateTime, fmtShort, num, Pager, PageHead, Region, Seg, SelectField, useCrumbs } from "../ui";

const LIMIT = 50;

const TYPE_LABEL: Record<string, string> = {
  over_limit: "Above its plan",
  usage_mismatch: "Usage not logged",
  usage_spike: "Usage spike",
  high_failure_rate: "Posts failing",
  link_guessing: "Link guessing",
  link_volume_spike: "Many client links",
  repeat_signups: "Repeat sign-ups",
  backup_missing: "Backup missing",
};

const METRIC_TEXT: Record<string, string> = {
  posts_created: "posts created",
  posts_published: "posts published",
  media_uploaded_bytes: "bytes uploaded",
};

const n = (v: unknown) => (typeof v === "number" ? num(v) : String(v ?? "?"));
const day = (v: unknown) => (typeof v === "string" ? fmtShort(`${v}T12:00:00`) : "");

/** One line in plain words: what the check saw. Details hold counts only. */
function describe(a: AdminAlert, featureName: (key: string) => string): string {
  const d = a.details as Record<string, unknown>;
  switch (a.alert_type) {
    case "over_limit":
      return d.limit === 0
        ? `${featureName(String(d.metric))} is off on its plan, but it uses ${n(d.actual)}.`
        : `${featureName(String(d.metric))}: ${n(d.actual)}, the plan allows ${n(d.limit)}.`;
    case "usage_mismatch":
      return `${day(d.day)}: ${n(d.actual)} ${METRIC_TEXT[String(d.metric)] ?? d.metric} in the tables, ${n(d.logged)} in the usage log. Some work was not counted against the plan.`;
    case "usage_spike":
      return `${day(d.day)}: ${n(d.actual)} posts created, against about ${n(d.daily_average_before)} a day the week before.`;
    case "high_failure_rate":
      return `${day(d.day)}: ${n(d.failed)} of ${n(d.finished)} publishing jobs failed or need review (${n(d.percent)}%).`;
    case "link_guessing":
      return `${n(d.invalid_tokens)} wrong client-link codes from one address in an hour.`;
    case "link_volume_spike":
      return `${n(d.links_last_24h)} client approval links created in 24 hours.`;
    case "backup_missing": {
      const last = typeof d.last === "string" ? `The last one is from ${fmtDateTime(d.last)}.` : "There is none yet.";
      return `${d.what === "copy" ? "No fresh backup in the second place" : "No fresh database backup"} for ${n(d.limit_hours)} hours. ${last}${d.problem ? ` ${String(d.problem)}` : ""}`;
    }
    default:
      return Object.entries(d).map(([k, v]) => `${k}: ${n(v)}`).join(", ");
  }
}

export function AlertsPage() {
  useCrumbs([["Alerts"]]);
  const [params, setParams] = useSearchParams();
  const state = params.get("state") ?? "live";
  const type = params.get("type") ?? "";
  const page = Number(params.get("page") ?? "1") || 1;
  const q = useAdmin<AdminAlertList>(["alerts"], "/alerts", { state, alert_type: type, page, limit: LIMIT });
  const features = useFeatures();
  const openSlip = useSlip();
  const featureName = (k: string) => features.data?.find((f) => f.key === k)?.name ?? k;
  const update = (next: Record<string, string>) => {
    const p = new URLSearchParams(params);
    Object.entries(next).forEach(([k, v]) => (v ? p.set(k, v) : p.delete(k)));
    if (!("page" in next)) p.delete("page");
    setParams(p);
  };

  const change = (a: AdminAlert, next: "acknowledged" | "resolved") => {
    const path = `/alerts/${a.id}`;
    const label = TYPE_LABEL[a.alert_type] ?? a.alert_type;
    openSlip({
      title: next === "acknowledged" ? `Acknowledge: ${label}` : `Resolve: ${label}`,
      lede: next === "acknowledged"
        ? "Marks it as seen. It stays on the list, and the nightly check keeps it up to date."
        : "Takes it off the list. If the cause is still there at the next check, a new alert opens. Your reason is kept with the alert.",
      diff: () => [["status", a.status, next]],
      action: "ALERT_UPDATE", entity: `Alert, ${label}${a.workspace_name ? `, ${a.workspace_name}` : ""}`,
      method: "PATCH", path, confirm: next === "acknowledged" ? "Acknowledge" : "Resolve",
      submit: (_v, reason) => adminSend("PATCH", path, { status: next }, reason).then(() => undefined),
    });
  };

  return (
    <>
      <PageHead
        title="Alerts"
        accent="Watch"
        lede="What the nightly usage check and the client-link scan found. Each subject has one live alert, kept up to date until you resolve it."
      />
      <div className="toolbar">
        <Seg legend="Show" value={state} onChange={(v) => update({ state: v === "live" ? "" : v })} options={[["live", "Open"], ["resolved", "Resolved"], ["all", "All"]]} />
        <SelectField label="Kind" value={type} onChange={(v) => update({ type: v })} options={[["", "Any kind"], ...Object.entries(TYPE_LABEL)]} />
      </div>
      <section className="panel" aria-label="Alerts">
        <Region
          q={q}
          what="alerts"
          rows={5}
          isEmpty={(d) => d.items.length === 0}
          empty={state === "live" && !type
            ? { title: "Nothing to look at", text: "No workspace is above its plan, every usage log matches, and nothing unusual was seen." }
            : { title: "No alerts match", text: "Nothing was recorded with these filters.", action: <Link className="btn" to="/admin/alerts">Clear filters</Link> }}
        >
          {(d) => (
            <>
              <div className="table-scroll">
                <table className="table">
                  <thead>
                    <tr>
                      <th scope="col">Alert</th><th scope="col">Workspace</th><th scope="col">What was seen</th>
                      <th scope="col">Last seen</th><th scope="col">Status</th><th scope="col"><span className="visually-hidden">Actions</span></th>
                    </tr>
                  </thead>
                  <tbody>
                    {d.items.map((a) => (
                      <tr key={a.id} className={a.status === "open" && a.severity !== "info" ? "is-flagged" : undefined}>
                        <td><div className="name"><strong>{TYPE_LABEL[a.alert_type] ?? a.alert_type}</strong><span>first {fmtShort(a.first_seen_at)}</span></div></td>
                        <td>{a.workspace_id ? <Link to={`/admin/workspaces/${a.workspace_id}/usage`}>{a.workspace_name ?? "Workspace"}</Link> : <span className="muted">Whole platform</span>}</td>
                        <td>{describe(a, featureName)}{a.resolution_note && <div className="small muted">Resolved: {a.resolution_note}</div>}</td>
                        <td>{fmtDateTime(a.last_seen_at)}</td>
                        <td>
                          {a.status === "open" && <Chip tone="bad">Open</Chip>}
                          {a.status === "acknowledged" && <Chip tone="cool">Acknowledged</Chip>}
                          {a.status === "resolved" && <Chip tone="ok">Resolved</Chip>}
                        </td>
                        <td>
                          <div className="actions-cell">
                            {a.status === "open" && <button className="btn btn--ghost" type="button" onClick={() => change(a, "acknowledged")}>Acknowledge</button>}
                            {a.status !== "resolved" && <button className="btn" type="button" onClick={() => change(a, "resolved")}>Resolve</button>}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <Pager page={page} limit={LIMIT} total={d.total} noun="alerts" onPage={(p) => update({ page: String(p) })} />
            </>
          )}
        </Region>
        <div className="panel__foot"><span>The usage check runs every night at 00:30 UTC for the day before. Settings for spikes and failure rates are under Platform settings.</span></div>
      </section>
    </>
  );
}
