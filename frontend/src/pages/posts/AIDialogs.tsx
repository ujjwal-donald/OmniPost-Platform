/**
 * AI writing in Post Studio: Write with AI, Rewrite, Suggest hashtags.
 *
 * Each dialog asks the API (which holds the brand profile and the plan's
 * allowance), shows what came back with any problems the server found (too
 * long for a network, a word the brand avoids), and hands the chosen text to
 * the editor with its generation id. Saving the post with that id is what
 * marks it AI-assisted. Nothing is published or approved from here.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, RotateCcw, Sparkles, TriangleAlert } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { REWRITE_LABEL, type AIUse, type RewriteStyle } from "@/lib/ai";
import { api, ApiError, type Brand, type Schemas } from "@/lib/api";
import { formatDate } from "@/lib/format";
import { useAiAllowance } from "@/lib/queries";
import { cn } from "@/lib/utils";

type AIResponse = Schemas["AIResponse"];
type AIOption = Schemas["AIOption"];

const PLATFORMS = ["instagram", "facebook", "linkedin"];
const BRIEF_MAX = 2000;

function useAsk<T>(path: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: T) => api<AIResponse>(path, { method: "POST", body }),
    // Every answer (or refusal) changes what is left of the month's allowance.
    onSettled: () => qc.invalidateQueries({ queryKey: ["ai-allowance"] }),
  });
}

const errorText = (e: unknown) => (e instanceof ApiError ? e.message : "The AI writer couldn’t be reached. Please try again.");

// ── Shared pieces ──────────────────────────────────────────────────────
/** How much of the month's AI allowance is used, and what is sent where. */
export function AllowanceNote() {
  const allowance = useAiAllowance();
  const a = allowance.data;
  let usage: ReactNode = null;
  if (a && a.limit_tokens != null && a.limit_tokens > 0) {
    const percent = Math.min(100, Math.round((a.used_tokens / a.limit_tokens) * 100));
    usage = (
      <div className="flex flex-col gap-1.5">
        <div className="flex items-center justify-between text-xs">
          <span>AI use this month</span>
          <span className="num font-mono">{percent}%</span>
        </div>
        <div
          role="progressbar"
          aria-label="AI use this month"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={percent}
          className="h-1.5 overflow-hidden rounded-full bg-muted"
        >
          <div className={cn("h-full rounded-full", percent >= 90 ? "bg-danger" : "bg-primary")} style={{ width: `${percent}%` }} />
        </div>
        <span className="text-xs text-muted-foreground">Resets on {formatDate(a.resets_at)}.</span>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-3 border-t pt-3">
      {usage}
      <p className="m-0 text-xs leading-5 text-muted-foreground">
        Your brand profile and the text you give here are sent to our AI provider to write suggestions. Read them before you use them:
        nothing is posted until someone approves it.
      </p>
    </div>
  );
}

function Problems({ items }: { items: string[] }) {
  if (items.length === 0) return null;
  return (
    <ul className="m-0 flex flex-col gap-1 p-0 text-[13px] text-warning">
      {items.map((p) => (
        <li key={p} className="flex list-none items-start gap-1.5">
          <TriangleAlert className="mt-0.5 size-3.5 flex-none" aria-hidden="true" /> {p}
        </li>
      ))}
    </ul>
  );
}

function Thinking() {
  return (
    <div className="flex flex-col gap-3" aria-busy="true" aria-label="Writing">
      <Skeleton className="h-24 rounded-xl" />
      <Skeleton className="h-24 rounded-xl" />
      <Skeleton className="h-24 rounded-xl" />
    </div>
  );
}

function ErrorLine({ error }: { error: unknown }) {
  return (
    <p role="alert" className="m-0 rounded-lg border border-danger-border bg-danger-soft/60 px-3 py-2 text-sm">
      {errorText(error)}
    </p>
  );
}

function OptionCard({ option, index, onUse, showExtras }: { option: AIOption; index: number; onUse: () => void; showExtras: boolean }) {
  return (
    <li className="flex list-none flex-col gap-2 rounded-xl border bg-card p-4">
      <span className="eyebrow" style={{ fontSize: 11 }}>
        Option {index + 1}
      </span>
      <p className="m-0 text-[15px] leading-6 whitespace-pre-wrap">{option.caption}</p>
      {showExtras && option.hashtags.length > 0 && (
        <p className="m-0 text-[13px] text-accent-foreground">{option.hashtags.map((h) => `#${h}`).join(" ")}</p>
      )}
      {showExtras && option.cta && <p className="m-0 text-[13px] text-muted-foreground">Button: {option.cta}</p>}
      <Problems items={option.problems} />
      <Button size="sm" className="self-start" onClick={onUse} aria-label={`Use option ${index + 1}`}>
        <Check aria-hidden="true" /> Use this
      </Button>
    </li>
  );
}

// ── Write with AI ──────────────────────────────────────────────────────
export function AIWriteDialog({ open, brand, onClose, onUse }: { open: boolean; brand: Brand | undefined; onClose: () => void; onUse: (u: AIUse) => void }) {
  const [brief, setBrief] = useState("");
  const ask = useAsk<{ brief: string; platforms: string[] }>(`/brands/${brand?.id}/ai/captions`);
  const run = () => ask.mutate({ brief: brief.trim(), platforms: PLATFORMS });

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90svh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Write with AI</DialogTitle>
          <DialogDescription>
            Say what the post is about. You get three options in {brand?.name ?? "the brand"}’s voice to start from.
          </DialogDescription>
        </DialogHeader>
        <form
          className="flex flex-col gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (brief.trim()) run();
          }}
        >
          <Label htmlFor="ai-brief">What’s the post about?</Label>
          <textarea
            id="ai-brief"
            rows={3}
            maxLength={BRIEF_MAX}
            value={brief}
            onChange={(e) => setBrief(e.target.value)}
            placeholder="e.g. Diwali offer: 20% off all cakes, ends Sunday"
            className="block w-full resize-y rounded-xl border bg-card px-4 py-3 text-[15px] leading-6 outline-none focus:border-primary/60"
          />
          <span className="text-xs text-muted-foreground">Include the facts that matter (dates, prices, places). The AI won’t invent them.</span>
          <Button type="submit" className="mt-1 self-start" disabled={!brief.trim() || ask.isPending || !brand} loading={ask.isPending}>
            <Sparkles aria-hidden="true" /> {ask.data ? "Write three more" : "Write three options"}
          </Button>
        </form>
        {ask.isPending ? (
          <Thinking />
        ) : ask.isError ? (
          <ErrorLine error={ask.error} />
        ) : ask.data ? (
          <ol className="m-0 flex flex-col gap-3 p-0">
            {ask.data.options.map((o, i) => (
              <OptionCard
                key={i}
                index={i}
                option={o}
                showExtras
                onUse={() => onUse({ generationId: ask.data.generation_id, caption: o.caption ?? "", hashtags: o.hashtags, cta: o.cta })}
              />
            ))}
          </ol>
        ) : null}
        <AllowanceNote />
      </DialogContent>
    </Dialog>
  );
}

// ── Rewrite ────────────────────────────────────────────────────────────
export function AIRewriteDialog({
  style,
  brand,
  caption,
  hashtags,
  cta,
  onClose,
  onUse,
}: {
  style: RewriteStyle | null;
  brand: Brand | undefined;
  caption: string;
  hashtags: string[];
  cta: string;
  onClose: () => void;
  onUse: (u: AIUse) => void;
}) {
  const ask = useAsk<{ caption: string; style: RewriteStyle; platforms: string[]; hashtags: string[]; cta: string | null }>(
    `/brands/${brand?.id}/ai/rewrite`,
  );
  const run = () => style && ask.mutate({ caption, style, platforms: PLATFORMS, hashtags, cta: cta.trim() || null });
  // Ask once when the dialog opens for a style; "Try again" asks again.
  const asked = useRef<string | null>(null);
  useEffect(() => {
    if (style && asked.current !== style) {
      asked.current = style;
      run();
    }
    if (!style) asked.current = null;
    // eslint-disable-next-line react-hooks/exhaustive-deps -- run only when the style changes
  }, [style]);

  return (
    <Dialog open={!!style} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90svh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Rewrite: {style ? REWRITE_LABEL[style].toLowerCase() : ""}</DialogTitle>
          <DialogDescription>Three versions of your caption. Hashtags and the button text stay as they are.</DialogDescription>
        </DialogHeader>
        {ask.isPending ? (
          <Thinking />
        ) : ask.isError ? (
          <ErrorLine error={ask.error} />
        ) : ask.data ? (
          <ol className="m-0 flex flex-col gap-3 p-0">
            {ask.data.options.map((o, i) => (
              <OptionCard key={i} index={i} option={o} showExtras={false} onUse={() => onUse({ generationId: ask.data.generation_id, caption: o.caption ?? "" })} />
            ))}
          </ol>
        ) : null}
        <Button variant="outline" className="self-start" onClick={run} disabled={ask.isPending}>
          <RotateCcw aria-hidden="true" /> Try again
        </Button>
        <AllowanceNote />
      </DialogContent>
    </Dialog>
  );
}

// ── Suggest hashtags ───────────────────────────────────────────────────
export function AIHashtagsDialog({
  open,
  brand,
  caption,
  current,
  onClose,
  onUse,
}: {
  open: boolean;
  brand: Brand | undefined;
  caption: string;
  current: string[];
  onClose: () => void;
  onUse: (u: AIUse) => void;
}) {
  const ask = useAsk<{ caption: string; platforms: string[] }>(`/brands/${brand?.id}/ai/hashtags`);
  const [picked, setPicked] = useState<string[]>([]);
  useEffect(() => {
    if (open) {
      setPicked([]);
      ask.mutate({ caption, platforms: PLATFORMS });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- ask once each time it opens
  }, [open]);
  const have = new Set(current.map((h) => h.toLowerCase()));
  const tags = (ask.data?.options[0]?.hashtags ?? []).filter((t) => !have.has(t.toLowerCase()));
  const toggle = (t: string) => setPicked((p) => (p.includes(t) ? p.filter((x) => x !== t) : [...p, t]));

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90svh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Suggest hashtags</DialogTitle>
          <DialogDescription>Tap the ones you want, then add them to the post.</DialogDescription>
        </DialogHeader>
        {ask.isPending ? (
          <Skeleton className="h-20 rounded-xl" />
        ) : ask.isError ? (
          <ErrorLine error={ask.error} />
        ) : ask.data && tags.length === 0 ? (
          <p className="m-0 text-sm text-muted-foreground">Nothing new: the post already has these hashtags.</p>
        ) : (
          <div role="group" aria-label="Suggested hashtags" className="flex flex-wrap gap-2">
            {tags.map((t) => {
              const on = picked.includes(t);
              return (
                <button
                  key={t}
                  type="button"
                  aria-pressed={on}
                  onClick={() => toggle(t)}
                  className={cn(
                    "min-h-9 rounded-full border px-3 text-sm transition-colors duration-150",
                    on ? "border-primary bg-accent text-accent-foreground" : "bg-card hover:bg-surface-hover",
                  )}
                >
                  #{t}
                </button>
              );
            })}
          </div>
        )}
        <div className="flex flex-wrap gap-2">
          <Button
            disabled={!ask.data || picked.length === 0}
            onClick={() => onUse({ generationId: ask.data!.generation_id, hashtags: picked })}
          >
            <Check aria-hidden="true" /> Add {picked.length || ""} {picked.length === 1 ? "hashtag" : "hashtags"}
          </Button>
          <Button variant="outline" disabled={!ask.data || tags.length === 0} onClick={() => setPicked(tags)}>
            Select all
          </Button>
        </div>
        <AllowanceNote />
      </DialogContent>
    </Dialog>
  );
}
