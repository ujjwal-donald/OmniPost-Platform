/** Shared by the AI writing dialogs and Post Studio (pages/posts/AIDialogs.tsx). */

/** What the editor receives when someone picks an AI option. */
export type AIUse = { generationId: string; caption?: string; hashtags?: string[]; cta?: string | null };

export type RewriteStyle = "shorter" | "friendlier" | "more_formal" | "brand_language";

export const REWRITE_LABEL: Record<RewriteStyle, string> = {
  shorter: "Shorter",
  friendlier: "Friendlier",
  more_formal: "More formal",
  brand_language: "In the brand’s language",
};
