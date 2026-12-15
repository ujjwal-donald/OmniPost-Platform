import type { Brand } from "./api";

/** The AI writer reads this many (backend services/ai/prompts.py `banned_terms`). */
export const BANNED_TERMS_MAX = 50;

/** "Words to avoid" as typed: separated by commas or new lines, no blanks or repeats. */
export function parseBannedTerms(text: string): string[] {
  const seen = new Set<string>();
  return text
    .split(/[,\n]/)
    .map((t) => t.trim())
    .filter((t) => {
      const key = t.toLowerCase();
      if (!t || seen.has(key)) return false;
      seen.add(key);
      return true;
    });
}

/** A brand's saved words, ready for the form. Guidelines may hold a list or one comma-separated string. */
export function bannedTermsText(guidelines: Brand["brand_guidelines"]): string {
  const raw = (guidelines as { banned_terms?: unknown } | null | undefined)?.banned_terms;
  const list = typeof raw === "string" ? raw.split(",") : Array.isArray(raw) ? raw : [];
  return parseBannedTerms(list.filter((t): t is string => typeof t === "string").join(", ")).join(", ");
}
