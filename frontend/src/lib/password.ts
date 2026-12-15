/** Mirrors the backend's rule (RegisterRequest): 8+ characters, at most 72 bytes (bcrypt). */
export function passwordProblem(pw: string): string | null {
  if (pw.length < 8) return "Use at least 8 characters.";
  if (new TextEncoder().encode(pw).length > 72) return "That password is too long (72 bytes at most).";
  return null;
}

/**
 * A rough guide for the strength meter, never a rule: 0 empty, 1 too short (under the
 * backend's 8), then 2 fair, 3 good, 4 strong as it gets longer and mixes kinds of character.
 */
export function passwordStrength(pw: string): 0 | 1 | 2 | 3 | 4 {
  if (!pw) return 0;
  if (pw.length < 8) return 1;
  const kinds = [/[a-z]/, /[A-Z]/, /\d/, /[^A-Za-z0-9]/].filter((r) => r.test(pw)).length;
  let level = 2;
  if (pw.length >= 12) level++;
  if (kinds >= 3) level++;
  return Math.min(level, 4) as 2 | 3 | 4;
}
