/**
 * Client memory: the rules a client's posts must follow, and what they asked
 * for before. A panel beside the caption in Post Studio, and the full list on
 * the Brands page. For the team only; the client never sees it.
 * Plan: docs/client_memory_plan.md.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { BookmarkPlus, ChevronDown, Plus } from "lucide-react";
import { useEffect, useId, useState, type ReactNode } from "react";
import { Link } from "react-router";
import { toast } from "sonner";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { api, ApiError } from "@/lib/api";
import {
  count,
  dayLabel,
  localDay,
  memoryKey,
  RULE_MAX,
  sourceOf,
  useClientComments,
  useClientMemory,
  type ClientComment,
  type ClientRule,
  type RuleSource,
} from "@/lib/clientMemory";
import { formatDate, platformName } from "@/lib/format";
import { cn } from "@/lib/utils";

import { InlineLoadError } from "./common";

type BrandRef = { id: string; name: string };

const RULES_SHOWN = 5;
const COMMENTS_SHOWN = 2;
const linkButton = "font-semibold text-accent-foreground hover:underline hover:underline-offset-4";
const errorText = (e: unknown) => (e instanceof ApiError ? e.message : "Something went wrong.");

// ── One rule, one comment ──────────────────────────────────────────────
function RuleItem({ rule, children }: { rule: ClientRule; children?: ReactNode }) {
  const about = [rule.asked_by_name, rule.asked_on && dayLabel(rule.asked_on)].filter(Boolean).join(" · ");
  return (
    <li className="flex list-none flex-wrap items-baseline justify-between gap-x-4 gap-y-0.5 py-2 text-sm">
      <span className="min-w-0 font-medium [overflow-wrap:anywhere]">{rule.rule}</span>
      <span className="flex flex-wrap items-baseline gap-x-3 text-xs text-muted-foreground">
        {about}
        {children}
      </span>
    </li>
  );
}

function CommentItem({ comment, here, onKeep, children }: { comment: ClientComment; here?: string; onKeep?: () => void; children?: ReactNode }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <li className="flex list-none flex-col gap-1 py-2.5 text-sm">
      <p className="m-0 whitespace-pre-wrap [overflow-wrap:anywhere]">“{comment.words}”</p>
      <p className="m-0 text-xs text-muted-foreground">
        {comment.said_by ?? "Someone"} ({comment.from_client ? "client" : "team"}) · {formatDate(comment.created_at)} ·{" "}
        {comment.post_id === here ? (
          "on this post"
        ) : (
          <>
            on <Link to={`/posts/${comment.post_id}`} className="underline underline-offset-2">{comment.post_title || "Untitled post"}</Link>
          </>
        )}
      </p>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-[13px]">
        <button type="button" className={linkButton} aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)}>
          What the post said
        </button>
        {comment.has_rule ? <span className="text-muted-foreground">Kept as a rule</span> : onKeep && (
          <button type="button" className={linkButton} onClick={onKeep}>
            Keep as a rule
          </button>
        )}
        {children}
      </div>
      {open && (
        <div id={id} className="mt-1 flex flex-col gap-2 rounded-lg border bg-surface-subtle px-3 py-2 text-[13px]">
          {comment.wording ? (
            comment.wording.map((w) => (
              <div key={w.platforms.join() || "shared"}>
                {comment.wording!.length > 1 && (
                  <p className="m-0 text-xs text-muted-foreground">{w.platforms.length ? w.platforms.map(platformName).join(", ") : "Shared text"}</p>
                )}
                <p className="m-0 whitespace-pre-wrap [overflow-wrap:anywhere]">{w.text || "No text"}</p>
              </div>
            ))
          ) : (
            <p className="m-0 text-muted-foreground">The wording at that time wasn’t saved.</p>
          )}
        </div>
      )}
    </li>
  );
}

// ── Adding or changing a rule ──────────────────────────────────────────
type Editing = { rule?: ClientRule; source?: RuleSource };

function RuleForm({ brand, editing, onDone }: { brand: BrandRef; editing: Editing; onDone: () => void }) {
  const { rule, source } = editing;
  const qc = useQueryClient();
  // A short comment is often nearly the rule already: start from it.
  const [text, setText] = useState(rule?.rule ?? (source && source.words.length <= RULE_MAX ? source.words.replace(/\s+/g, " ") : ""));
  const [name, setName] = useState(rule?.asked_by_name ?? "");
  const [day, setDay] = useState(rule ? (rule.asked_on ?? "") : localDay(new Date()));
  const save = useMutation({
    mutationFn: () => {
      const body = source
        ? { rule: text, source_log_id: source.logId, asked_on: localDay(new Date(source.at)) }
        : { rule: text, asked_by_name: name.trim() || null, asked_on: day || null };
      const path = `/brands/${brand.id}/memory/rules`;
      return rule ? api(`${path}/${rule.id}`, { method: "PATCH", body }) : api(path, { method: "POST", body });
    },
    onSuccess: () => {
      toast.success(rule ? "Rule changed." : "Rule saved.");
      void qc.invalidateQueries({ queryKey: memoryKey(brand.id) });
      onDone();
    },
    onError: (e) => toast.error(errorText(e)),
  });
  return (
    <form
      className="flex flex-col gap-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (text.trim() && !save.isPending) save.mutate();
      }}
    >
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="rule-text">Rule</Label>
        <Textarea id="rule-text" autoFocus maxLength={RULE_MAX} rows={2} value={text} placeholder="e.g. Never mention discounts or offers" onChange={(e) => setText(e.target.value)} />
        <p className="m-0 text-xs text-muted-foreground">Something true for all their posts. Say exactly what you mean: “Never write the word sale” still allows “50% off”. Write only what you could show the client.</p>
      </div>
      {source ? (
        <p className="m-0 border-l-2 pl-3 text-[13px] text-muted-foreground">
          From {source.saidBy ?? "someone"}, {formatDate(source.at)}: <span className="whitespace-pre-wrap [overflow-wrap:anywhere]">“{source.words}”</span>
        </p>
      ) : (
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="rule-who">Who asked for it (optional)</Label>
            <Input id="rule-who" maxLength={120} value={name} onChange={(e) => setName(e.target.value)} />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="rule-day">When (optional)</Label>
            <Input id="rule-day" type="date" max={localDay(new Date())} value={day} onChange={(e) => setDay(e.target.value)} />
          </div>
        </div>
      )}
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" className="btn-depth" disabled={!text.trim() || save.isPending}>
          {save.isPending ? "Saving…" : "Save rule"}
        </Button>
      </DialogFooter>
    </form>
  );
}

const formTitle = (e: Editing) => (e.rule ? "Change the rule" : e.source ? "Keep as a rule" : "Add a rule");

export function RuleDialog({ brand, editing, onClose }: { brand: BrandRef; editing: Editing | null; onClose: () => void }) {
  return (
    <Dialog open={!!editing} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90svh] overflow-y-auto sm:max-w-lg">
        {editing && (
          <>
            <DialogHeader>
              <DialogTitle>
                {formTitle(editing)} · {brand.name}
              </DialogTitle>
              <DialogDescription>Your team sees it whenever they write for {brand.name}.</DialogDescription>
            </DialogHeader>
            <RuleForm brand={brand} editing={editing} onDone={onClose} />
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}

// ── Post Studio: beside the caption ────────────────────────────────────
export function ClientMemoryPanel({ brand, postId }: { brand: BrandRef; postId?: string }) {
  const memory = useClientMemory(brand.id);
  // Closed on a phone, where it would push the caption off the screen.
  const [open, setOpen] = useState(() => window.matchMedia("(min-width: 640px)").matches);
  const [allRules, setAllRules] = useState(false);
  const [editing, setEditing] = useState<Editing | null>(null);
  const [showAll, setShowAll] = useState(false);
  const m = memory.data;
  if (!m && !memory.isError) return null;
  const nothing = !!m && !m.rules.length && !m.comments_total;
  const rules = m ? (allRules ? m.rules : m.rules.slice(0, RULES_SHOWN)) : [];
  return (
    <section aria-labelledby="memory-h" className="rounded-xl border bg-card">
      <h2 id="memory-h" className="m-0 text-sm font-medium">
        <button
          type="button"
          aria-expanded={open}
          aria-controls="memory-body"
          onClick={() => setOpen(!open)}
          className="flex w-full flex-wrap items-center justify-between gap-x-3 gap-y-0.5 px-4 py-3 text-left"
        >
          <span>What this client asked for</span>
          <span className="flex items-center gap-2 text-xs font-normal text-muted-foreground">
            {m && (nothing ? "Nothing yet" : `${count(m.rules.length, "rule")}, ${count(m.comments_total, "comment")}`)}
            <ChevronDown className={cn("size-4 transition-transform duration-150", open && "rotate-180")} aria-hidden="true" />
          </span>
        </button>
      </h2>
      {open && (
        <div id="memory-body" className="flex flex-col gap-3 border-t px-4 py-3">
          {!m ? (
            <InlineLoadError what="the client memory" onRetry={() => void memory.refetch()} />
          ) : (
            <>
              {nothing && (
                <p className="m-0 text-sm text-muted-foreground">
                  When a client asks for changes, it shows here. If you already know what they like, add a rule.
                </p>
              )}
              {rules.length > 0 && (
                <ul aria-label="Rules" className="m-0 divide-y p-0">
                  {rules.map((r) => (
                    <RuleItem key={r.id} rule={r} />
                  ))}
                </ul>
              )}
              {m.comments.length > 0 && (
                <div className={cn(rules.length > 0 && "border-t pt-3")}>
                  <h3 className="m-0 text-xs font-medium text-muted-foreground">Recent comments</h3>
                  <ul className="m-0 divide-y p-0">
                    {m.comments.slice(0, COMMENTS_SHOWN).map((c) => (
                      <CommentItem key={c.log_id} comment={c} here={postId} onKeep={() => setEditing({ source: sourceOf(c) })} />
                    ))}
                  </ul>
                </div>
              )}
              <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-[13px]">
                <Button size="sm" variant="outline" onClick={() => setEditing({})}>
                  <Plus aria-hidden="true" /> Add a rule
                </Button>
                {m.rules.length > RULES_SHOWN && (
                  <button type="button" className={linkButton} onClick={() => setAllRules(!allRules)}>
                    {allRules ? "Show fewer rules" : `Show all ${m.rules.length} rules`}
                  </button>
                )}
                {!nothing && (
                  <button type="button" className={linkButton} onClick={() => setShowAll(true)}>
                    Open the client memory
                  </button>
                )}
              </div>
            </>
          )}
        </div>
      )}
      <RuleDialog brand={brand} editing={editing} onClose={() => setEditing(null)} />
      {showAll && <ClientMemoryDialog brand={brand} onClose={() => setShowAll(false)} />}
    </section>
  );
}

/** Under a request for changes: the moment someone is reading it anyway. */
export function KeepAsRule({ brand, source }: { brand: BrandRef; source: RuleSource }) {
  const memory = useClientMemory(brand.id);
  const [editing, setEditing] = useState<Editing | null>(null);
  const m = memory.data;
  // Hidden from the memory, or a rule already: nothing to offer.
  const hidden = m && m.comments.length === m.comments_total && !m.comments.some((c) => c.log_id === source.logId);
  if (!m || hidden || m.rules.some((r) => r.source_log_id === source.logId)) return null;
  return (
    <>
      <Button size="sm" variant="outline" className="mt-3" onClick={() => setEditing({ source })}>
        <BookmarkPlus aria-hidden="true" /> Keep as a rule
      </Button>
      <RuleDialog brand={brand} editing={editing} onClose={() => setEditing(null)} />
    </>
  );
}

// ── The whole memory of a brand ────────────────────────────────────────
export function ClientMemoryDialog({ brand, onClose }: { brand: BrandRef; onClose: () => void }) {
  const qc = useQueryClient();
  const memory = useClientMemory(brand.id);
  const [typed, setTyped] = useState("");
  const [search, setSearch] = useState("");
  useEffect(() => {
    const t = window.setTimeout(() => setSearch(typed.trim()), 300);
    return () => window.clearTimeout(t);
  }, [typed]);
  const comments = useClientComments(brand.id, search);
  const [editing, setEditing] = useState<Editing | null>(null);
  const [asking, setAsking] = useState<{ remove: ClientRule } | { hide: ClientComment } | null>(null);
  const act = useMutation({
    mutationFn: (a: NonNullable<typeof asking>) =>
      "remove" in a
        ? api<{ message: string }>(`/brands/${brand.id}/memory/rules/${a.remove.id}`, { method: "DELETE" })
        : api<{ message: string }>(`/brands/${brand.id}/memory/comments/${a.hide.log_id}/hide`, { method: "POST" }),
    onSuccess: (r) => {
      toast.success(r.message);
      void qc.invalidateQueries({ queryKey: memoryKey(brand.id) });
    },
    onError: (e) => toast.error(errorText(e)),
  });

  const m = memory.data;
  const full = !!m && m.rules.length >= m.max_rules;
  const found = comments.data?.pages.flatMap((p) => p.items) ?? [];
  const total = comments.data?.pages[0]?.total ?? 0;
  const removing = asking && "remove" in asking;
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90svh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>
            {editing ? formTitle(editing) : "Client memory"} · {brand.name}
          </DialogTitle>
          <DialogDescription>
            {editing ? `Your team sees it whenever they write for ${brand.name}.` : "What this client wants, for everyone on your team. The client never sees this."}
          </DialogDescription>
        </DialogHeader>

        {editing ? (
          <RuleForm brand={brand} editing={editing} onDone={() => setEditing(null)} />
        ) : memory.isError ? (
          <InlineLoadError what="the client memory" onRetry={() => void memory.refetch()} />
        ) : !m ? (
          <p className="m-0 text-sm text-muted-foreground">Loading…</p>
        ) : (
          <div className="flex min-w-0 flex-col gap-6">
            <section aria-labelledby="rules-h">
              <div className="flex items-center justify-between gap-3">
                <h3 id="rules-h" className="m-0 text-sm font-medium">
                  Rules <span className="font-normal text-muted-foreground">{m.rules.length} of {m.max_rules}</span>
                </h3>
                <Button size="sm" variant="outline" disabled={full} onClick={() => setEditing({})}>
                  <Plus aria-hidden="true" /> Add a rule
                </Button>
              </div>
              {full && <p className="m-0 mt-1 text-xs text-muted-foreground">That’s the most a brand can have. Remove one to add another.</p>}
              {m.rules.length ? (
                <ul className="m-0 divide-y p-0">
                  {m.rules.map((r) => (
                    <RuleItem key={r.id} rule={r}>
                      {r.created_by_name && <span>saved by {r.created_by_name}</span>}
                      {r.can_edit && (
                        <>
                          <button type="button" className={linkButton} aria-label={`Change the rule: ${r.rule}`} onClick={() => setEditing({ rule: r })}>
                            Change
                          </button>
                          <button type="button" className="hover:text-foreground" aria-label={`Remove the rule: ${r.rule}`} onClick={() => setAsking({ remove: r })}>
                            Remove
                          </button>
                        </>
                      )}
                      {r.source_words && <span className="w-full whitespace-pre-wrap [overflow-wrap:anywhere]">“{r.source_words}”</span>}
                    </RuleItem>
                  ))}
                </ul>
              ) : (
                <p className="m-0 mt-2 text-sm text-muted-foreground">No rules yet. Add what your team already knows about this client.</p>
              )}
            </section>

            <section aria-labelledby="comments-h">
              <h3 id="comments-h" className="m-0 text-sm font-medium">
                Comments <span className="font-normal text-muted-foreground">{m.comments_total}</span>
              </h3>
              {m.comments_total === 0 ? (
                <p className="m-0 mt-2 text-sm text-muted-foreground">When someone asks for changes to a post, it shows here.</p>
              ) : (
                <>
                  <Input type="search" aria-label="Search the comments" placeholder="Search the comments" maxLength={100} value={typed} onChange={(e) => setTyped(e.target.value)} className="mt-2" />
                  <p className="sr-only" role="status">{search && !comments.isFetching ? `${count(total, "comment")} found` : ""}</p>
                  {comments.isError ? (
                    <div className="mt-2 text-sm"><InlineLoadError what="the comments" onRetry={() => void comments.refetch()} /></div>
                  ) : found.length ? (
                    <ul className="m-0 divide-y p-0">
                      {found.map((c) => (
                        <CommentItem key={c.log_id} comment={c} onKeep={full ? undefined : () => setEditing({ source: sourceOf(c) })}>
                          {m.can_hide && (
                            <button type="button" className="text-muted-foreground hover:text-foreground" onClick={() => setAsking({ hide: c })}>
                              Hide
                            </button>
                          )}
                        </CommentItem>
                      ))}
                    </ul>
                  ) : (
                    <p className="m-0 mt-2 text-sm text-muted-foreground">{comments.isPending ? "Loading…" : "No comments match."}</p>
                  )}
                  {comments.hasNextPage && (
                    <Button size="sm" variant="outline" disabled={comments.isFetchingNextPage} onClick={() => void comments.fetchNextPage()}>
                      {comments.isFetchingNextPage ? "Loading…" : "Show more"}
                    </Button>
                  )}
                </>
              )}
            </section>
          </div>
        )}

        <AlertDialog open={!!asking} onOpenChange={(o) => !o && setAsking(null)}>
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>{removing ? "Remove this rule?" : "Hide this comment?"}</AlertDialogTitle>
              <AlertDialogDescription>
                {removing
                  ? "Your team stops seeing it. This can’t be undone."
                  : "It leaves the client memory, and its words leave any rule made from it. The post’s approval record still keeps it. You can’t bring it back here."}
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel>Cancel</AlertDialogCancel>
              <AlertDialogAction onClick={() => asking && act.mutate(asking)}>{removing ? "Remove rule" : "Hide comment"}</AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      </DialogContent>
    </Dialog>
  );
}
