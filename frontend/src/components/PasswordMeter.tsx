import { passwordStrength } from "@/lib/password";
import { cn } from "@/lib/utils";

const LEVELS = [
  { label: "", width: "0%", bar: "bg-transparent" },
  { label: "Too short", width: "20%", bar: "bg-destructive" },
  { label: "Fair", width: "50%", bar: "bg-amber-500" },
  { label: "Good", width: "75%", bar: "bg-primary" },
  { label: "Strong", width: "100%", bar: "bg-emerald-500" },
] as const;

/** A bar under a new-password field that fills smoothly as the password gets stronger (motion item 12). */
export function PasswordMeter({ password }: { password: string }) {
  const level = LEVELS[passwordStrength(password)];
  return (
    <div className="flex items-center gap-3">
      <div aria-hidden="true" className="h-1.5 flex-1 overflow-hidden rounded-full bg-border">
        <div
          className={cn("h-full rounded-full transition-[width,background-color] duration-(--dur-slow) ease-(--ease-out)", level.bar)}
          style={{ width: level.width }}
        />
      </div>
      <span className="min-w-16 text-right text-xs text-muted-foreground" aria-live="polite">
        {level.label}
      </span>
    </div>
  );
}
