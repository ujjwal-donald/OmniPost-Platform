/**
 * The second step of staff sign-in: setting up the phone app, backup codes,
 * and the gate in front of the staff console. The API enforces all of it
 * (backend app/services/second_step.py); this only shows the way.
 */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Copy, Download } from "lucide-react";
import { QRCodeSVG } from "qrcode.react";
import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { toast } from "sonner";

import { LoadError } from "@/components/common";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api, ApiError, type Schemas } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatDateTime } from "@/lib/format";
import { PRODUCT_NAME } from "@/lib/product";

import { AuthLayout } from "./AuthLayout";
import { CodeField } from "./CodeField";

const message = (e: unknown) => (e instanceof ApiError ? e.message : "That did not go through. Try again in a minute.");
const post = <T,>(path: string, body: object) => api<T>(`/auth/second-step${path}`, { method: "POST", body });

function useSecondStep(enabled = true) {
  return useQuery({ queryKey: ["second-step"], queryFn: () => api<Schemas["SecondStepStatus"]>("/auth/second-step"), enabled });
}

function Problem({ text }: { text: string | null }) {
  if (!text) return null;
  return (
    <Alert variant="destructive" role="alert">
      <AlertDescription>{text}</AlertDescription>
    </Alert>
  );
}

/** Shown once, right after they are made. */
function BackupCodesView({ codes, onDone, doneLabel }: { codes: string[]; onDone: () => void; doneLabel: string }) {
  const { user } = useAuth();
  const [saved, setSaved] = useState(false);
  const [copied, setCopied] = useState(false);
  const text = `${PRODUCT_NAME} staff backup codes for ${user?.email}\nEach code works once.\n\n${codes.join("\n")}\n`;
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
    } catch {
      toast.error("Couldn’t copy. Download them, or write them down.");
    }
  }
  function download() {
    const url = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = "staff-backup-codes.txt";
    a.click();
    URL.revokeObjectURL(url);
  }
  return (
    <div className="flex flex-col gap-4">
      <p className="m-0 text-muted-foreground">
        If you lose your phone, one of these codes signs you in. Each works once. Keep them somewhere safe that is not your phone. They are shown only now.
      </p>
      <ul aria-label="Backup codes" className="m-0 grid grid-cols-2 gap-x-6 gap-y-1.5 rounded-lg border bg-surface-subtle p-4 font-mono text-sm">
        {codes.map((c) => (
          <li key={c} className="list-none">{c}</li>
        ))}
      </ul>
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="outline" onClick={copy}>
          {copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />} {copied ? "Copied" : "Copy"}
        </Button>
        <Button type="button" variant="outline" onClick={download}>
          <Download aria-hidden="true" /> Download
        </Button>
      </div>
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" className="size-4 accent-primary" checked={saved} onChange={(e) => setSaved(e.target.checked)} />
        I have saved my backup codes
      </label>
      <Button type="button" size="lg" disabled={!saved} onClick={onDone}>
        {doneLabel}
      </Button>
    </div>
  );
}

/** Password, then the QR code and its first code, then the backup codes. */
function PhoneSetup({ replacing, onDone, doneLabel }: { replacing: boolean; onDone: () => void; doneLabel: string }) {
  const { user, adopt } = useAuth();
  const [password, setPassword] = useState("");
  const [oldCode, setOldCode] = useState("");
  const [setup, setSetup] = useState<Schemas["SecondStepSetup"] | null>(null);
  const [code, setCode] = useState("");
  const [codes, setCodes] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function run(e: FormEvent, step: () => Promise<void>) {
    e.preventDefault();
    if (busy) return;
    setError(null);
    setBusy(true);
    try {
      await step();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  if (codes) return <BackupCodesView codes={codes} onDone={onDone} doneLabel={doneLabel} />;
  if (setup) {
    return (
      <form
        className="flex flex-col gap-4"
        noValidate
        onSubmit={(e) =>
          run(e, async () => {
            const session = await post<Schemas["SecondStepEnabled"]>("/enable", { code });
            adopt(session); // every other session, and the token used until now, has ended
            setCodes(session.backup_codes);
          })
        }
      >
        <ol className="m-0 flex list-decimal flex-col gap-1.5 pl-5 text-sm">
          <li>Open an authenticator app on your phone, such as Google Authenticator or Microsoft Authenticator.</li>
          <li>Add an account and scan this code.</li>
          <li>Type the 6 digits the app shows.</li>
        </ol>
        {/* Always dark on white: phone cameras don't read the reverse well. */}
        <span className="self-center rounded-xl border bg-white p-4">
          <QRCodeSVG value={setup.otpauth_url} size={176} title="QR code for your authenticator app" />
        </span>
        <details className="text-sm">
          <summary className="cursor-pointer text-muted-foreground">Can’t scan it? Type this key into the app</summary>
          <p className="m-0 mt-2 font-mono text-sm break-all select-all">{setup.secret.match(/.{1,4}/g)?.join(" ")}</p>
        </details>
        <Problem text={error} />
        <CodeField id="setup-code" value={code} onChange={setCode} backup={false} />
        <Button type="submit" size="lg" disabled={busy || code.trim().length < 6} loading={busy}>
          {replacing ? "Use this phone" : "Turn on"}
        </Button>
      </form>
    );
  }
  return (
    <form
      className="flex flex-col gap-4"
      noValidate
      onSubmit={(e) => run(e, async () => setSetup(await post<Schemas["SecondStepSetup"]>("/setup", { password, code: oldCode || null })))}
    >
      <Problem text={error} />
      <input type="hidden" name="username" autoComplete="username" value={user?.email ?? ""} readOnly />
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="setup-password">Your password</Label>
        <Input id="setup-password" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} className="h-11" />
      </div>
      {replacing && <CodeField id="old-code" value={oldCode} onChange={setOldCode} />}
      <Button type="submit" size="lg" disabled={busy || !password || (replacing && !oldCode.trim())} loading={busy}>
        Continue
      </Button>
    </form>
  );
}

/** In front of the staff console: nothing behind it loads until this session passed the second step. */
export function SecondStepGate({ children }: { children: ReactNode }) {
  const { logout } = useAuth();
  const qc = useQueryClient();
  const status = useSecondStep();
  // Stays on the backup codes until they are saved, even when the status is read again meanwhile.
  const [settingUp, setSettingUp] = useState(false);
  const missing = status.data !== undefined && !status.data.enabled_at;
  useEffect(() => {
    if (missing) setSettingUp(true);
  }, [missing]);

  if (settingUp || missing) {
    return (
      <AuthLayout>
        <h2 className="text-2xl font-semibold">Protect your staff login</h2>
        <p className="text-muted-foreground">
          This login can see every customer, so a password alone is not enough. From now on you also type a code from your phone. Setting it up takes about two minutes.
        </p>
        <PhoneSetup
          replacing={false}
          doneLabel="Go to the staff console"
          onDone={() => {
            void qc.invalidateQueries({ queryKey: ["second-step"] }).then(() => setSettingUp(false));
          }}
        />
        <Button type="button" variant="ghost" className="self-start" onClick={() => void logout()}>
          Sign out
        </Button>
      </AuthLayout>
    );
  }
  if (status.data?.passed) return children;
  if (status.data) {
    return (
      <AuthLayout>
        <h2 className="text-2xl font-semibold">Sign in again</h2>
        <p className="text-muted-foreground">The staff console needs a code from your phone. Sign out, then sign in with your password and the code.</p>
        <Button type="button" size="lg" onClick={() => void logout()}>
          Sign out
        </Button>
      </AuthLayout>
    );
  }
  if (status.isError) {
    return (
      <main className="mx-auto flex min-h-svh max-w-md flex-col justify-center px-4">
        <LoadError what="the staff console" onRetry={() => void status.refetch()} />
      </main>
    );
  }
  return <div className="min-h-svh" role="status" aria-label="Loading" />;
}

/** On the profile page: a new phone, or new backup codes. */
export function SecondStepSettings() {
  const status = useSecondStep();
  const qc = useQueryClient();
  const [open, setOpen] = useState<"phone" | "codes" | null>(null);
  const [code, setCode] = useState("");
  const [codes, setCodes] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const close = () => {
    setOpen(null);
    setCode("");
    setCodes(null);
    setError(null);
    void qc.invalidateQueries({ queryKey: ["second-step"] });
  };
  async function renew(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setError(null);
    setBusy(true);
    try {
      setCodes((await post<Schemas["BackupCodes"]>("/backup-codes", { code })).backup_codes);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  if (status.isError) return <LoadError what="the second step" onRetry={() => void status.refetch()} />;
  if (!status.data) return <p className="m-0 text-muted-foreground">Loading…</p>;
  if (!status.data.enabled_at && !open) {
    return <p className="m-0 text-muted-foreground">Not set up yet. Open the staff console to set it up.</p>;
  }
  if (codes) return <BackupCodesView codes={codes} onDone={close} doneLabel="Done" />;
  if (open === "phone") {
    return (
      <div className="flex flex-col gap-4">
        <p className="m-0 text-muted-foreground">Your old phone keeps working until the new one is set up. You also get new backup codes.</p>
        <PhoneSetup replacing doneLabel="Done" onDone={close} />
        <Button type="button" variant="ghost" className="self-start" onClick={close}>Cancel</Button>
      </div>
    );
  }
  if (open === "codes") {
    return (
      <form className="flex flex-col gap-4" onSubmit={renew} noValidate>
        <p className="m-0 text-muted-foreground">You get ten new codes. The old ones stop working.</p>
        <Problem text={error} />
        <CodeField id="renew-code" value={code} onChange={setCode} />
        <div className="flex gap-2">
          <Button type="submit" disabled={busy || !code.trim()} loading={busy}>Make new codes</Button>
          <Button type="button" variant="ghost" onClick={close}>Cancel</Button>
        </div>
      </form>
    );
  }
  const left = status.data.backup_codes_left;
  return (
    <div className="flex flex-col gap-4">
      <p className="m-0">
        On since {formatDateTime(status.data.enabled_at)}. You sign in with your password and a code from your phone.
      </p>
      <p className={left <= 3 ? "m-0 text-warning" : "m-0 text-muted-foreground"}>
        {left === 0 ? "You have no backup codes left. Make new ones now." : `${left} backup ${left === 1 ? "code" : "codes"} left.`}
      </p>
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="outline" onClick={() => setOpen("phone")}>Use a new phone</Button>
        <Button type="button" variant="outline" onClick={() => setOpen("codes")}>New backup codes</Button>
      </div>
    </div>
  );
}
