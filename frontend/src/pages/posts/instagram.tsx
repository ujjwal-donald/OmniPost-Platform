import { Bookmark, ChevronLeft, ChevronRight, Ellipsis, Heart, ImageIcon, MessageCircle, Send } from "lucide-react";
import { useRef, useState, type CSSProperties } from "react";

import { SafeImage } from "@/components/SafeImage";
import type { Post } from "@/lib/api";
import { initials } from "@/lib/brandColor";
import { formatDuration, type PostFormat } from "@/lib/format";
import { cn } from "@/lib/utils";

type Media = Post["media"];

export type InstagramNotice = { text: string; label: string; switchTo?: PostFormat };

const isGif = (url: string) => /\.gif($|\?)/i.test(url);
const isWebm = (url: string) => /\.webm($|\?)/i.test(url);

/** Mirrors InstagramAdapter.validate_media, so the editor says it before publishing does. */
export function instagramNotice(media: Media, format: PostFormat): InstagramNotice | undefined {
  const videos = media.filter((m) => m.media_type === "video");
  const only = media.length === 1 ? media[0] : undefined;
  const seconds = only?.duration_seconds ?? undefined;

  if (format === "reel") {
    if (!media.length) return { text: "A Reel needs a video.", label: "Needs a video" };
    if (!only || !videos.length) return { text: "A Reel is exactly one video, with nothing else attached.", label: "One video only", switchTo: "feed" };
  } else if (!media.length) {
    return { text: `Instagram needs a photo${format === "story" ? " or a video" : ""}.`, label: "Needs a photo" };
  } else if (format === "story" && !only) {
    return { text: "A Story is one photo or one video. Remove the others, or post them as a carousel.", label: "One file only", switchTo: "feed" };
  } else if (format === "feed" && only && videos.length) {
    return { text: "Instagram posts a single video as a Reel.", label: "Choose Reel", switchTo: "reel" };
  }

  if (videos.some((m) => isWebm(m.media_url))) return { text: "Instagram accepts MP4 or MOV videos, not WEBM.", label: "Wrong video type" };
  if (media.some((m) => isGif(m.media_url))) return { text: "Instagram doesn’t accept GIFs. Use a JPG, PNG or WEBP photo.", label: "No GIFs" };
  if (videos.length && seconds !== undefined && format !== "feed") {
    if (seconds < 3) return { text: "The video must be at least 3 seconds long.", label: "Too short" };
    const longest = format === "story" ? 60 : 900;
    if (seconds > longest + 0.5)
      return { text: `A ${format === "story" ? "Story" : "Reel"} can be at most ${formatDuration(longest)} long. This video is ${formatDuration(seconds)}.`, label: "Too long" };
  }
  const ratio = only?.width && only.height ? only.width / only.height : undefined;
  if (format === "feed" && ratio && ratio < 0.79) return { text: "This photo is too tall for a post (4:5 at most). Crop it, or post it as a Story.", label: "Too tall", switchTo: "story" };
  if (format === "feed" && ratio && ratio > 1.92) return { text: "This photo is too wide for a post (1.91:1 at most). Crop it.", label: "Too wide" };
  return undefined;
}

const CHOICES: { value: PostFormat; label: string; hint: string }[] = [
  { value: "feed", label: "Post", hint: "One photo, or several as a carousel" },
  { value: "reel", label: "Reel", hint: "One video, 3 seconds to 15 minutes" },
  { value: "story", label: "Story", hint: "One photo or video, gone after 24 hours" },
];

/** Post, Reel or Story, with what's wrong with the attached files for that choice. */
export function InstagramFormatPicker({
  value,
  notice,
  disabled,
  onChange,
}: {
  value: PostFormat;
  notice: InstagramNotice | undefined;
  disabled: boolean;
  onChange: (next: PostFormat) => void;
}) {
  const switchTo = notice?.switchTo && CHOICES.find((c) => c.value === notice.switchTo);
  return (
    <fieldset id="ig-format" disabled={disabled} className="m-0 flex min-w-0 flex-col gap-2 border-0 p-0">
      <legend className="mb-2 p-0 text-sm">Post to Instagram as</legend>
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
        {CHOICES.map((c) => (
          <label
            key={c.value}
            className={cn(
              "flex cursor-pointer items-start gap-2.5 rounded-xl border px-3 py-2.5 transition-colors duration-150 has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-ring",
              value === c.value ? "border-primary/60 bg-accent/70" : "bg-card hover:bg-surface-hover",
              disabled && "cursor-not-allowed opacity-70",
            )}
          >
            <input type="radio" name="ig-format" value={c.value} checked={value === c.value} onChange={() => onChange(c.value)} className="mt-1 accent-primary" />
            <span>
              <span className="block text-sm">{c.label}</span>
              <span className="block text-xs text-muted-foreground">{c.hint}</span>
            </span>
          </label>
        ))}
      </div>
      <div role="status">
        {notice && (
          <p className="m-0 text-[13px] text-warning">
            {notice.text}{" "}
            {switchTo && !disabled && (
              <button type="button" className="font-semibold underline underline-offset-4" onClick={() => onChange(switchTo.value)}>
                Switch to {switchTo.label}
              </button>
            )}
          </p>
        )}
      </div>
    </fieldset>
  );
}

function Item({ item, className }: { item: Media[number]; className: string }) {
  return item.media_type === "video" ? (
    <video src={item.media_url} controls muted playsInline preload="metadata" className={className} />
  ) : (
    <SafeImage retry src={item.media_url} alt={item.alt_text ?? ""} className={cn(className, "text-white/70")} />
  );
}

/** Every item takes the shape of the first, within Instagram's 4:5 to 1.91:1. */
function shapeOf(first: Media[number]): number {
  if (!first.width || !first.height) return 1;
  return Math.min(1.91, Math.max(0.8, first.width / first.height));
}

/** Swipe, or use the arrows. */
function Carousel({ media }: { media: Media }) {
  const strip = useRef<HTMLDivElement>(null);
  const [index, setIndex] = useState(0);
  const at = Math.min(index, media.length - 1);
  const go = (to: number) => strip.current?.scrollTo({ left: to * strip.current.clientWidth, behavior: "smooth" });
  const arrow = "absolute top-1/2 grid size-8 -translate-y-1/2 place-items-center rounded-full bg-white/85 text-black disabled:hidden";
  return (
    <>
      <div className="relative">
        <div
          ref={strip}
          tabIndex={0}
          role="group"
          aria-label={`Carousel, ${media.length} items`}
          onScroll={(e) => setIndex(Math.round(e.currentTarget.scrollLeft / Math.max(1, e.currentTarget.clientWidth)))}
          className="flex snap-x snap-mandatory [scrollbar-width:none] overflow-x-auto"
          style={{ aspectRatio: shapeOf(media[0]!) }}
        >
          {media.map((m) => (
            <Item key={m.id} item={m} className="size-full flex-none snap-center bg-zinc-950 object-cover" />
          ))}
        </div>
        <span className="num absolute top-3 right-3 rounded-full bg-black/70 px-2.5 py-1 text-xs text-white">
          {at + 1}/{media.length}
        </span>
        <button type="button" aria-label="Previous item" disabled={at === 0} onClick={() => go(at - 1)} className={cn(arrow, "left-2")}>
          <ChevronLeft className="size-4" aria-hidden="true" />
        </button>
        <button type="button" aria-label="Next item" disabled={at === media.length - 1} onClick={() => go(at + 1)} className={cn(arrow, "right-2")}>
          <ChevronRight className="size-4" aria-hidden="true" />
        </button>
      </div>
      <div aria-hidden="true" className="flex justify-center gap-1 pt-3">
        {media.map((m, i) => (
          <span key={m.id} className={cn("size-1.5 rounded-full", i === at ? "bg-[#0095f6]" : "bg-white/30")} />
        ))}
      </div>
    </>
  );
}

/** The post as followers will see it on Instagram, in the chosen format. */
export function InstagramPreview({
  accountName,
  brandStyle,
  format,
  media,
  caption,
  tags,
  ctaLine,
}: {
  accountName: string;
  brandStyle?: CSSProperties;
  format: PostFormat;
  media: Media;
  caption: string;
  tags: string;
  ctaLine: string;
}) {
  const handle = accountName.toLowerCase().replace(/[^a-z0-9]+/g, "") || "yourbrand";
  const avatar = (size: string) => (
    <span style={brandStyle} className={cn("brand-tile grid flex-none place-items-center rounded-full text-[11px] font-medium", size)}>
      {initials(accountName) || "·"}
    </span>
  );
  const nothing = (needs: string) => (
    <span className="flex items-center gap-2 text-[13px] text-white/60">
      <ImageIcon className="size-4" aria-hidden="true" />
      {needs}
    </span>
  );
  const first = media[0];

  if (format !== "feed") {
    const story = format === "story";
    return (
      <article
        aria-label={`Instagram ${story ? "Story" : "Reel"} preview`}
        className="relative mx-auto aspect-[9/16] w-full max-w-[300px] overflow-hidden rounded-2xl border border-white/[0.08] bg-black text-white shadow-[0_24px_48px_-16px_rgb(0_0_0/0.6)]"
      >
        {first ? (
          <Item item={first} className={cn("absolute inset-0 size-full", story ? "object-contain" : "object-cover")} />
        ) : (
          <div className="absolute inset-0 grid place-items-center">{nothing(story ? "Add a photo or video" : "Add a video")}</div>
        )}
        {/* Clicks go through to the video's own controls. */}
        <div className="pointer-events-none absolute inset-x-0 top-0 bg-gradient-to-b from-black/60 to-transparent px-3 pt-2 pb-8">
          {story && <span aria-hidden="true" className="mb-3 block h-0.5 rounded-full bg-white/80" />}
          <div className="flex items-center gap-2 text-[13px] font-semibold">
            {avatar("size-7")} {handle}
          </div>
        </div>
        {!story && (
          <div className="pointer-events-none absolute inset-x-0 bottom-14 flex items-end gap-3 bg-gradient-to-t from-black/70 to-transparent px-3 pt-10 pb-2">
            <p className="m-0 line-clamp-3 min-w-0 flex-1 text-[13px] leading-[18px] break-words whitespace-pre-line">
              {[caption, tags, ctaLine].filter(Boolean).join("\n") || <span className="text-white/70">Your caption will appear here.</span>}
            </p>
            <span aria-hidden="true" className="flex flex-col gap-4">
              <Heart className="size-5" strokeWidth={1.75} />
              <MessageCircle className="size-5" strokeWidth={1.75} />
              <Send className="size-5" strokeWidth={1.75} />
            </span>
          </div>
        )}
      </article>
    );
  }

  return (
    <article
      aria-label="Instagram post preview"
      className="relative mx-auto w-full max-w-[400px] overflow-hidden rounded-2xl border border-white/[0.08] bg-black text-white shadow-[0_24px_48px_-16px_rgb(0_0_0/0.6)]"
    >
      <header className="flex h-14 items-center justify-between px-3">
        <div className="flex items-center gap-3">
          {avatar("size-8")}
          <div className="leading-tight">
            <p className="text-[13px] font-semibold">{handle}</p>
            <p className="text-[11px] text-white/60">{accountName}</p>
          </div>
        </div>
        <Ellipsis className="size-5 text-white/80" aria-hidden="true" />
      </header>
      {!first ? (
        <div className="grid aspect-square place-items-center bg-zinc-950">{nothing("Instagram needs a photo")}</div>
      ) : media.length > 1 ? (
        <Carousel media={media} />
      ) : (
        <div style={{ aspectRatio: shapeOf(first) }}>
          <Item item={first} className="size-full bg-zinc-950 object-cover" />
        </div>
      )}
      <div className="flex h-12 items-center justify-between px-3">
        <div className="flex items-center gap-4">
          <Heart className="size-5" strokeWidth={1.75} aria-hidden="true" />
          <MessageCircle className="size-5" strokeWidth={1.75} aria-hidden="true" />
          <Send className="size-5" strokeWidth={1.75} aria-hidden="true" />
        </div>
        <Bookmark className="size-5" strokeWidth={1.75} aria-hidden="true" />
      </div>
      <div className="px-3 pb-4 text-[13px] leading-[18px] whitespace-pre-line">
        {!caption && !tags ? (
          <p className="m-0 text-white/50">Your caption will appear here.</p>
        ) : (
          <>
            <p className="m-0">
              <span className="mr-1 font-semibold">{handle}</span>
              {caption}
            </p>
            {tags && <p className="m-0 mt-1 text-[#e0f1ff]">{tags}</p>}
            {ctaLine && <p className="m-0 mt-1">{ctaLine}</p>}
          </>
        )}
      </div>
    </article>
  );
}
