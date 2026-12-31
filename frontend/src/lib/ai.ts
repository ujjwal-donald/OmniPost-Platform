/** Shared by the AI writing dialogs and Post Studio (pages/posts/AIDialogs.tsx). */

import type { Schemas } from "./api";

/** What the editor receives when someone picks an AI option. */
export type AIUse = { generationId: string; caption?: string; hashtags?: string[]; cta?: string | null };

/** Something the AI saw in one of the post's photos that may break a client's rule. */
export type PhotoWarning = Schemas["AIPhotoWarning"];

export type RewriteStyle = "shorter" | "friendlier" | "more_formal" | "brand_language";

export const REWRITE_LABEL: Record<RewriteStyle, string> = {
  shorter: "Shorter",
  friendlier: "Friendlier",
  more_formal: "More formal",
  brand_language: "In the brand’s language",
};

/** Backend schemas/ai.py PERSONAL_LIMIT_MIN: a smaller personal limit could never fit one request. */
export const PERSONAL_LIMIT_MIN = 10_000;

export const tokens = (n: number) => n.toLocaleString("en-IN");

/** A person's own AI limit in words: none of their own, off, or a number of tokens. */
export function limitText(limit: number | null | undefined): string {
  if (limit == null) return "Shares the workspace allowance";
  if (limit === 0) return "AI writing off";
  return `Limit ${tokens(limit)} tokens a month`;
}
