import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

/** One code: from the app, or a backup code when `backup` is allowed. */
export function CodeField({ id, value, onChange, backup = true }: { id: string; value: string; onChange: (v: string) => void; backup?: boolean }) {
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>6-digit code</Label>
      <Input
        id={id}
        autoFocus
        autoComplete="one-time-code"
        inputMode={backup ? "text" : "numeric"}
        autoCapitalize="none"
        spellCheck={false}
        maxLength={20}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        aria-describedby={`${id}-help`}
        className="h-11 font-mono text-lg tracking-widest"
      />
      <p id={`${id}-help`} className="m-0 text-[13px] text-muted-foreground">
        From the authenticator app on your phone.{backup && " No phone? Type one of your backup codes instead."}
      </p>
    </div>
  );
}
