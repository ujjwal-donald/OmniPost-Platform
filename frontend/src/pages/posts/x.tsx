import { BarChart2, Heart, ImageIcon, MessageCircle, Repeat2 } from "lucide-react";
import type { CSSProperties } from "react";

import { SafeImage } from "@/components/SafeImage";
import type { Post } from "@/lib/api";
import { initials } from "@/lib/brandColor";
import { cn } from "@/lib/utils";

/** The X logo (lucide's "X" icon is a close button). */
export function XLogo({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true" className={className}>
      <path d="M18.244 2.25h3.308l-7.227 8.26 8.502 11.24H16.17l-5.214-6.817L4.99 21.75H1.68l7.73-8.835L1.254 2.25H8.08l4.713 6.231zm-1.161 17.52h1.833L7.084 4.126H5.117z" />
    </svg>
  );
}

/** Mirrors XAdapter.validate_media. */
export function xMediaNotice(media: { media_type: string; media_url: string }[]): string | undefined {
  if (media.some((m) => m.media_type === "video")) return "X video posts aren't supported yet. Remove the video, or leave X out of this post.";
  if (media.some((m) => /\.gif($|\?)/i.test(m.media_url))) return "X accepts JPG, PNG or WEBP photos here, not GIFs. Replace the GIF, or leave X out of this post.";
  return undefined;
}

/** One photo wide; two side by side; three as one tall and two; four or more as a 2×2 grid. */
function Photos({ media }: { media: Post["media"] }) {
  const shown = media.slice(0, 4);
  const more = media.length - shown.length;
  return (
    <div role="group" aria-label={`${media.length} photo${media.length === 1 ? "" : "s"}`} className={cn("mt-3 grid aspect-[16/9] gap-0.5 overflow-hidden rounded-2xl border border-white/15", shown.length > 1 && "grid-cols-2", shown.length > 2 && "grid-rows-2")}>
      {shown.map((m, i) => (
        <div key={m.id} className={cn("relative min-h-0", shown.length === 3 && i === 0 && "row-span-2")}>
          <SafeImage retry src={m.media_url} alt={m.alt_text ?? ""} className="absolute inset-0 size-full bg-zinc-950 object-cover text-white/70" />
          {more > 0 && i === 3 && <span className="absolute inset-0 grid place-items-center bg-black/55 text-2xl font-semibold text-white">+{more}</span>}
        </div>
      ))}
    </div>
  );
}

export function XPreview({ accountName, brandStyle, caption, tags, ctaLine, media }: {
  accountName: string;
  brandStyle?: CSSProperties;
  caption: string;
  tags: string;
  ctaLine: string;
  media: Post["media"];
}) {
  const notice = xMediaNotice(media);
  return (
    <article aria-label="X post preview" className="relative mx-auto flex w-full max-w-[480px] gap-3 overflow-hidden rounded-2xl border border-white/15 bg-black p-4 text-[#e7e9ea] shadow-[0_24px_48px_-16px_rgb(0_0_0/0.6)]">
      <span style={brandStyle} className="brand-tile grid size-10 flex-none place-items-center rounded-full text-xs font-medium">
        {initials(accountName) || "·"}
      </span>
      <div className="min-w-0 flex-1">
        <p className="flex items-center gap-1.5 text-[15px]">
          <span className="truncate font-bold">{accountName}</span>
          <span className="flex-none text-white/60">· Scheduled</span>
        </p>
        <div className="text-[15px] leading-5 break-words whitespace-pre-line">
          {caption || tags ? caption : <span className="text-white/60">Your caption will appear here.</span>}
          {tags && <span className="mt-5 block text-[#1d9bf0]">{tags}</span>}
          {ctaLine && <span className="mt-5 block">{ctaLine}</span>}
        </div>
        {notice ? (
          <p role="note" className="mt-3 flex items-start gap-2 rounded-lg border border-white/15 px-3 py-2 text-xs text-white/70">
            <ImageIcon className="mt-px size-3.5 flex-none" aria-hidden="true" />
            {notice}
          </p>
        ) : (
          media.length > 0 && <Photos media={media} />
        )}
        <div aria-hidden="true" className="mt-3 flex max-w-xs justify-between text-white/60">
          <MessageCircle className="size-[18px]" />
          <Repeat2 className="size-[18px]" />
          <Heart className="size-[18px]" />
          <BarChart2 className="size-[18px]" />
        </div>
      </div>
    </article>
  );
}
