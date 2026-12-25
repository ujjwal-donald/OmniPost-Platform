/** How X counts a post's length. The same rules as backend publishing/x_text.py. */
const LINK_LENGTH = 23;
const ENDINGS = "com|net|org|info|biz|app|dev|shop|store|online|site|io|ai|co|in|me|tv|us|uk|ca|au|de|fr|eu|ae|sg";
const LINK = new RegExp(
  `https?://[^\\s]+|(?<![@A-Za-z0-9_.\\-])(?:[a-z0-9](?:[a-z0-9\\-]*[a-z0-9])?\\.)+(?:${ENDINGS})(?![A-Za-z0-9_\\-])(?:/[^\\s]*)?`,
  "gi",
);
const PIECE = "[\\u{1F000}-\\u{1FAFF}\\u2190-\\u2BFF\\u3030\\u303D\\u3297\\u3299\\u203C\\u2049\\u2122\\u2139]";
const TONE = "\\uFE0F?[\\u{1F3FB}-\\u{1F3FF}]?";
const EMOJI = new RegExp(
  `[\\u{1F1E6}-\\u{1F1FF}]{2}|[0-9#*]\\uFE0F?\\u20E3|[\\u00A9\\u00AE]\\uFE0F|${PIECE}${TONE}(?:\\u200D${PIECE}${TONE})*[\\u{E0020}-\\u{E007F}]*`,
  "gu",
);

export function xLength(text: string): number {
  let links = 0;
  let emoji = 0;
  const rest = text
    .normalize("NFC")
    .replace(LINK, (link) => {
      links++;
      // A full stop after a link is not part of it. A loop, not a regex: "[...]*$" on a very long link freezes the page.
      let end = link.length;
      while (end > 0 && ".,;:!?)]}'\"".includes(link[end - 1]!)) end--;
      return link.slice(end);
    })
    .replace(EMOJI, () => {
      emoji++;
      return "";
    });
  let length = links * LINK_LENGTH + emoji * 2;
  for (const ch of rest) {
    const c = ch.codePointAt(0)!;
    length += c <= 4351 || (c >= 8192 && c <= 8205) || (c >= 8208 && c <= 8223) || (c >= 8242 && c <= 8247) ? 1 : 2;
  }
  return length;
}
