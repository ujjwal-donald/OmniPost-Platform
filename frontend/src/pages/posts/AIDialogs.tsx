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
import { SafeImage } from "@/components/SafeImage";
import { Skeleton } from "@/components/ui/skeleton";
import { REWRITE_LABEL, type AIUse, type PhotoWarning, type RewriteStyle } from "@/lib/ai";
import { api, ApiError, type Brand, type Schemas } from "@/lib/api";
import { count, useMemoryOn } from "@/lib/clientMemory";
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
function UsageBar({ label, used, limit }: { label: string; used: number; limit: number }) {
  const percent = Math.min(100, Math.round((used / limit) * 100));
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex items-center justify-between text-xs">
        <span>{label}</span>
        <span className="num font-mono">{percent}%</span>
      </div>
      <div
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent}
        className="h-1.5 overflow-hidden rounded-full bg-muted"
      >
        <div className={cn("h-full rounded-full", percent >= 90 ? "bg-danger" : "bg-primary")} style={{ width: `${percent}%` }} />
      </div>
    </div>
  );
}

export function AllowanceNote({ photos = false }: { photos?: boolean }) {
  const memoryOn = useMemoryOn();
  const allowance = useAiAllowance();
  const a = allowance.data;
  const team = a && a.limit_tokens != null && a.limit_tokens > 0;
  const mine = a && a.my_limit_tokens != null && a.my_limit_tokens > 0;
  let usage: ReactNode = null;
  if (a && (team || mine)) {
    usage = (
      <div className="flex flex-col gap-2.5">
        {mine && <UsageBar label="Your AI use this month" used={a.my_used_tokens} limit={a.my_limit_tokens!} />}
        {team && <UsageBar label={mine ? "Your workspace’s AI use this month" : "AI use this month"} used={a.used_tokens} limit={a.limit_tokens!} />}
        <span className="text-xs text-muted-foreground">Resets on {formatDate(a.resets_at)}.</span>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-3 border-t pt-3">
      {usage}
      <p className="m-0 text-xs leading-5 text-muted-foreground">
        Your brand profile{memoryOn && ", the client’s rules"} and the text {photos ? "and photos " : ""}you give here are sent to our AI provider to write suggestions.
        {photos ? " Each photo uses about as much of the allowance as one more request." : ""} Read them before you use them:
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

/** Says the AI was given the client's rules, never that it kept them all. */
function RulesNote({ rules }: { rules: number | undefined }) {
  if (!rules) return null;
  return <p className="m-0 text-xs text-muted-foreground">The AI was given {count(rules, "rule")} from this client. It can still miss one, so read each option.</p>;
}

/** Now and then the AI leaves an option empty; the server drops it. */
function FewerNote({ got, again }: { got: number; again: string }) {
  if (got >= 3) return null;
  return <p className="m-0 text-[13px] text-warning">The AI wrote only {count(got, "option")} this time. Press “{again}” to ask again.</p>;
}

/** The photo itself may break a client's rule: said, never blocked. */
export function PhotoWarnings({ warnings, photoIds }: { warnings: PhotoWarning[]; photoIds: string[] }) {
  const shown = warnings.filter((w) => photoIds.includes(w.media_id));
  if (!shown.length) return null;
  return (
    <div role="status" className="flex items-start gap-3 rounded-xl border border-warning-border bg-warning-soft/60 px-4 py-3 text-sm leading-5">
      <TriangleAlert className="mt-0.5 size-4 flex-none text-warning" aria-hidden="true" />
      <div className="min-w-0 flex-1 text-secondary-foreground">
        <p className="m-0 font-medium text-foreground">{shown.length === 1 ? "A photo may break a client’s rule" : "Photos may break the client’s rules"}</p>
        <ul className="m-0 mt-1 flex flex-col gap-1 p-0">
          {shown.map((w) => (
            <li key={`${w.media_id} ${w.rule}`} className="list-none [overflow-wrap:anywhere]">
              Photo {photoIds.indexOf(w.media_id) + 1} shows “{w.shows}”. Rule: {w.rule}
            </li>
          ))}
        </ul>
        <p className="m-0 mt-1 text-[13px] text-muted-foreground">Check the photo yourself, and change it if the rule applies.</p>
      </div>
    </div>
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
/** A photo on the post the AI writer can look at (read on the server by id). */
export type AIPhoto = { id: string; url: string; alt: string };

/** Backend services/ai/images.py AI_MAX_PHOTOS. */
const AI_MAX_PHOTOS = 4;

/** The post's photos as toggles: the ticked ones are sent with the brief. */
function PhotoPicker({ photos, picked, onToggle }: { photos: AIPhoto[]; picked: string[]; onToggle: (id: string) => void }) {
  const full = picked.length >= AI_MAX_PHOTOS;
  return (
    <fieldset className="m-0 flex flex-col gap-2 border-0 p-0">
      <legend className="mb-2 text-sm font-medium">Write from the photos</legend>
      <div className="flex flex-wrap gap-2">
        {photos.map((photo, i) => {
          const on = picked.includes(photo.id);
          return (
            <button
              key={photo.id}
              type="button"
              aria-pressed={on}
              aria-label={`Photo ${i + 1}${photo.alt ? `: ${photo.alt}` : ""}`}
              disabled={!on && full}
              onClick={() => onToggle(photo.id)}
              className={cn(
                "relative size-20 overflow-hidden rounded-lg border-2 transition-[border-color,opacity] duration-150 disabled:cursor-not-allowed disabled:opacity-40",
                on ? "border-primary" : "border-transparent opacity-60 hover:opacity-100",
              )}
            >
              <SafeImage src={photo.url} alt="" className="size-full object-cover" />
              {on && (
                <span className="absolute top-1 right-1 grid size-5 place-items-center rounded-full bg-primary text-primary-foreground">
                  <Check className="size-3.5" aria-hidden="true" />
                </span>
              )}
            </button>
          );
        })}
      </div>
      <span className="text-xs text-muted-foreground">
        {picked.length === 0
          ? "No photos picked: the AI writes from your words only."
          : `The AI looks at ${picked.length === 1 ? "this photo" : `these ${picked.length} photos`}.${photos.length > AI_MAX_PHOTOS ? ` Up to ${AI_MAX_PHOTOS} at a time.` : ""}`}
      </span>
    </fieldset>
  );
}

export function AIWriteDialog({
  open,
  brand,
  photos = [],
  onClose,
  onUse,
  onPhotosChecked,
}: {
  open: boolean;
  brand: Brand | undefined;
  photos?: AIPhoto[];
  onClose: () => void;
  /** The AI looked at these photos: what it saw replaces what it said about them before. */
  onPhotosChecked: (mediaIds: string[], warnings: PhotoWarning[]) => void;
  onUse: (u: AIUse) => void;
}) {
  const [brief, setBrief] = useState("");
  const [picked, setPicked] = useState<string[]>([]);
  // Each time it opens, the post's first photos are ticked.
  const photoKey = photos.map((p) => p.id).join(",");
  useEffect(() => {
    if (open) setPicked(photos.slice(0, AI_MAX_PHOTOS).map((p) => p.id));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- reset when it opens or the photos change
  }, [open, photoKey]);
  const toggle = (id: string) => setPicked((p) => (p.includes(id) ? p.filter((x) => x !== id) : [...p, id]));
  // Sent in the post's order, whatever order they were ticked in.
  const mediaIds = photos.filter((p) => picked.includes(p.id)).map((p) => p.id);

  const ask = useAsk<{ brief: string; platforms: string[]; media_ids: string[] }>(`/brands/${brand?.id}/ai/captions`);
  const ready = !!brief.trim() || mediaIds.length > 0;
  const run = () =>
    ask.mutate(
      { brief: brief.trim(), platforms: PLATFORMS, media_ids: mediaIds },
      { onSuccess: (r) => onPhotosChecked(mediaIds, r.photo_warnings) },
    );
  const hasPhotos = photos.length > 0;

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90svh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>Write with AI</DialogTitle>
          <DialogDescription>
            {hasPhotos
              ? `Pick the photos and add a few words if you like. You get three options in ${brand?.name ?? "the brand"}’s voice to start from.`
              : `Say what the post is about. You get three options in ${brand?.name ?? "the brand"}’s voice to start from.`}
          </DialogDescription>
        </DialogHeader>
        <form
          className="flex flex-col gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (ready) run();
          }}
        >
          {hasPhotos && <PhotoPicker photos={photos} picked={picked} onToggle={toggle} />}
          <Label htmlFor="ai-brief" className={hasPhotos ? "mt-2" : undefined}>
            {hasPhotos ? "Anything to add? (optional)" : "What’s the post about?"}
          </Label>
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
          <Button type="submit" className="mt-1 self-start" disabled={!ready || ask.isPending || !brand} loading={ask.isPending}>
            <Sparkles aria-hidden="true" /> {ask.data ? "Write three more" : "Write three options"}
          </Button>
        </form>
        {ask.isPending ? (
          <Thinking />
        ) : ask.isError ? (
          <ErrorLine error={ask.error} />
        ) : ask.data ? (
          <>
            <PhotoWarnings warnings={ask.data.photo_warnings} photoIds={photos.map((p) => p.id)} />
            <RulesNote rules={ask.data.rules_followed} />
            <FewerNote got={ask.data.options.length} again="Write three more" />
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
          </>
        ) : null}
        <AllowanceNote photos={mediaIds.length > 0} />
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
        {ask.isSuccess && <FewerNote got={ask.data.options.length} again="Try again" />}
        {ask.isSuccess && <RulesNote rules={ask.data.rules_followed} />}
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
