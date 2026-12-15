/**
 * Accepting a team invitation: /join#<secret>, from the invitation email.
 * The secret stays in the URL fragment (browsers never send it to a server)
 * and is posted in a body. Opening the page changes nothing: mail scanners
 * open links too. Rules: backend/app/services/invitations.py.
 */
import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useState, type FormEvent, type ReactNode } from "react";
import { Link, useLocation, useNavigate } from "react-router";
import { toast } from "sonner";

import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { PasswordMeter } from "@/components/PasswordMeter";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { api, ApiError, type Schemas } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatDate, ROLE_LABEL } from "@/lib/format";
import { passwordProblem } from "@/lib/password";
import { PRIVACY_URL, PRODUCT_NAME, TERMS_URL } from "@/lib/product";
import { rememberWorkspace } from "@/lib/workspace";

import { AuthLayout } from "./auth/AuthLayout";

type View = Schemas["InvitationView"];
type Gone = { code: string; detail: string };

const WHAT: Record<string, string> = {
  member: "write posts and send them for approval",
  admin: "write, check and approve posts, and connect social accounts",
};

export function JoinPage() {
  const { hash } = useLocation();
  const token = useMemo(() => {
    try {
      return decodeURIComponent(hash.replace(/^#/, ""));
    } catch {
      return "";
    }
  }, [hash]);
  // A different link opened in the same tab starts from the beginning.
  return <Join key={token} token={token} />;
}

function Join({ token }: { token: string }) {
  const { status, user, login, logout, adopt } = useAuth();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [view, setView] = useState<View | null>(null);
  const [gone, setGone] = useState<Gone | null>(null);
  const [offline, setOffline] = useState(false);
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [agreed, setAgreed] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [declining, setDeclining] = useState(false);
  const [declined, setDeclined] = useState<string | null>(null);
  /** Joined: the app is loading. Without this the page would offer "Join" again for a moment. */
  const [entering, setEntering] = useState(false);

  useEffect(() => {
    const before = document.title;
    document.title = `Join a team · ${PRODUCT_NAME}`;
    return () => {
      document.title = before;
    };
  }, []);

  const load = useCallback(async () => {
    setOffline(false);
    try {
      setView(await api<View>("/invitations/view", { method: "POST", body: { token }, noRefresh: true }));
      setGone(null);
    } catch (e) {
      if (e instanceof ApiError && (e.status === 404 || e.status === 409)) setGone({ code: e.code ?? "", detail: e.message });
      else if (e instanceof ApiError && e.status === 422) setGone({ code: "incomplete", detail: "Open the full link from your email, or ask the team to send it again." });
      else setOffline(true);
    }
  }, [token]);
  useEffect(() => {
    void load();
  }, [load]);

  /** Into the team. Nothing from an earlier login on this device may linger. */
  function enter(workspaceId: string | null, team: string) {
    setEntering(true);
    rememberWorkspace(workspaceId);
    qc.clear();
    toast.success(`You joined ${team}.`);
    navigate("/", { replace: true });
  }

  /** The situation changed under us: show the matching screen. */
  function problem(e: unknown) {
    const err = e instanceof ApiError ? e : null;
    if (err?.code === "sign_in") {
      setPassword("");
      setError("This email has a login now. Sign in to join.");
      void load();
    } else if (err && ["not_valid", "already_joined", "ask_again"].includes(err.code ?? "")) {
      setGone({ code: err.code ?? "", detail: err.message });
    } else setError(err?.message ?? "Something went wrong. Please try again.");
  }

  async function run(what: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await what();
    } catch (e) {
      problem(e);
    } finally {
      setBusy(false);
    }
  }

  const accept = async () => {
    const r = await api<Schemas["InvitationJoined"]>("/invitations/accept", { method: "POST", body: { token } });
    enter(r.workspace_id, r.workspace_name);
  };
  const joinNew = (e: FormEvent) => {
    e.preventDefault();
    const bad = passwordProblem(password);
    if (bad) return setError(bad);
    if (!agreed) return setError("Please agree to the Terms of Service and Privacy Policy to join.");
    void run(async () => {
      const r = await api<Schemas["AuthResponse"]>("/invitations/join", {
        method: "POST",
        body: { token, full_name: name.trim(), password, accept_terms: agreed },
        noRefresh: true,
      });
      setEntering(true); // before adopt: from then on this page would see them as signed in
      adopt(r);
      enter(null, view!.workspace_name);
    });
  };
  const signInAndJoin = (e: FormEvent) => {
    e.preventDefault();
    void run(async () => {
      setEntering(true);
      try {
        await login(view!.email, password);
        await accept();
      } catch (err) {
        setEntering(false);
        throw err;
      }
    });
  };
  const decline = (stop: boolean) =>
    run(async () => {
      const r = await api<Schemas["MessageResponse"]>("/invitations/decline", { method: "POST", body: { token, stop }, noRefresh: true });
      setDeclined(r.message);
    });

  if (declined) {
    return (
      <Frame title="Done">
        <p className="text-muted-foreground">{declined} You can close this page.</p>
      </Frame>
    );
  }
  if (gone) {
    return (
      <Frame title={gone.code === "already_joined" ? "You’re already in" : gone.code === "incomplete" ? "This link is incomplete" : "This invitation doesn’t work"}>
        <p className="text-muted-foreground">{gone.detail}</p>
        {gone.code === "already_joined" && (
          <Button asChild size="lg" className="h-12 text-[15px]">
            <Link to="/">Open {PRODUCT_NAME}</Link>
          </Button>
        )}
      </Frame>
    );
  }
  if (offline) {
    return (
      <Frame title="Couldn’t load the invitation">
        <p className="text-muted-foreground">Check your connection and try again.</p>
        <Button size="lg" variant="outline" onClick={() => void load()}>Try again</Button>
      </Frame>
    );
  }
  if (!view || status === "loading" || entering) {
    return (
      <Frame title={entering && view ? `Opening ${view.workspace_name}` : "Your invitation"}>
        <div role="status" aria-label="Loading" className="flex flex-col gap-3">
          <Skeleton className="h-16" />
          <Skeleton className="h-12" />
        </div>
      </Frame>
    );
  }

  const signedInAs = status === "signed-in" ? user : null;
  const isThem = signedInAs?.email.toLowerCase() === view.email.toLowerCase();
  const alert = error && (
    <Alert variant="destructive" role="alert">
      <AlertDescription>{error}</AlertDescription>
    </Alert>
  );
  return (
    <Frame title={`Join ${view.workspace_name}`}>
      <p className="text-muted-foreground">
        {view.invited_by ?? "The team"} invited <strong className="text-foreground">{view.email}</strong> as a{" "}
        <strong className="text-foreground">{(ROLE_LABEL[view.role] ?? view.role).toLowerCase()}</strong>. You can{" "}
        {WHAT[view.role] ?? "work with the team"}. The invitation works until {formatDate(view.expires_at)}.
      </p>
      {signedInAs && !isThem ? (
        <>
          {alert}
          <Alert role="status">
            <AlertDescription>
              You’re signed in as {signedInAs.email}. This invitation is for {view.email}. Sign out to continue.
            </AlertDescription>
          </Alert>
          <Button size="lg" variant="outline" disabled={busy} onClick={() => void run(logout)}>Sign out</Button>
        </>
      ) : isThem ? (
        <>
          {alert}
          <Button size="lg" className="h-12 text-[15px]" disabled={busy} onClick={() => void run(accept)} loading={busy}>
            Join the team
          </Button>
        </>
      ) : view.account === "existing" ? (
        <form className="flex flex-col gap-4" onSubmit={signInAndJoin} noValidate>
          {alert}
          <p className="m-0 text-sm">You already have a login. Sign in to join.</p>
          <input type="hidden" name="username" autoComplete="username" value={view.email} readOnly />
          <div className="flex flex-col gap-1.5">
            <div className="flex items-baseline justify-between gap-3">
              <Label htmlFor="password">Password</Label>
              <Link to="/forgot-password" className="text-[13px] text-accent-foreground underline-offset-4 hover:underline">Forgot password?</Link>
            </div>
            <Input id="password" type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} className="h-11" />
          </div>
          <Button type="submit" size="lg" className="h-12 text-[15px]" disabled={busy || !password} loading={busy}>
            Sign in and join
          </Button>
        </form>
      ) : (
        <form className="flex flex-col gap-4" onSubmit={joinNew} noValidate>
          {alert}
          <input type="hidden" name="username" autoComplete="username" value={view.email} readOnly />
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="name">Your name</Label>
            <Input id="name" autoComplete="name" required maxLength={255} value={name} onChange={(e) => setName(e.target.value)} className="h-11" />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="password">Choose a password</Label>
            <Input id="password" type="password" autoComplete="new-password" required aria-describedby="pw-hint" value={password} onChange={(e) => setPassword(e.target.value)} className="h-11" />
            <PasswordMeter password={password} />
            <p id="pw-hint" className="m-0 text-xs text-muted-foreground">At least 8 characters. You sign in with {view.email} and this password.</p>
          </div>
          <div className="flex items-start gap-2.5">
            <input
              id="agree"
              type="checkbox"
              required
              checked={agreed}
              onChange={(e) => setAgreed(e.target.checked)}
              className="mt-0.5 size-5 shrink-0 accent-primary"
            />
            <label htmlFor="agree" className="text-sm text-muted-foreground">
              I agree to the{" "}
              <a href={TERMS_URL} target="_blank" rel="noopener" className="font-medium text-foreground underline underline-offset-4">
                Terms of Service
              </a>{" "}
              and{" "}
              <a href={PRIVACY_URL} target="_blank" rel="noopener" className="font-medium text-foreground underline underline-offset-4">
                Privacy Policy
              </a>
              .
            </label>
          </div>
          <Button type="submit" size="lg" className="h-12 text-[15px]" disabled={busy || !name.trim() || !password || !agreed} loading={busy}>
            Join the team
          </Button>
        </form>
      )}
      <div className="flex flex-col items-center gap-1 text-center text-[13px]">
        {!declining ? (
          <Button variant="link" size="sm" className="text-muted-foreground" onClick={() => setDeclining(true)}>Decline the invitation</Button>
        ) : (
          <>
            <p className="m-0 text-muted-foreground">Decline this invitation?</p>
            <div className="flex flex-wrap justify-center gap-2">
              <Button variant="outline" size="sm" disabled={busy} onClick={() => void decline(false)}>Decline</Button>
              <Button variant="outline" size="sm" disabled={busy} onClick={() => void decline(true)}>Decline and stop all invitations</Button>
              <Button variant="ghost" size="sm" disabled={busy} onClick={() => setDeclining(false)}>Go back</Button>
            </div>
          </>
        )}
      </div>
    </Frame>
  );
}

function Frame({ title, children }: { title: string; children: ReactNode }) {
  return (
    <AuthLayout>
      <h2 className="text-2xl font-semibold break-words">{title}</h2>
      {children}
    </AuthLayout>
  );
}
