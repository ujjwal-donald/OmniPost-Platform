/**
 * My profile: the signed-in person's own name and password. The email is the
 * sign-in name and can't be changed yet (a new address would have to be proved
 * first). Approval emails are in Settings, the theme in the account menu.
 *
 * `standalone`: shown without the app around it, to people in no workspace
 * (platform staff, or someone taken out of their only team).
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { lazy, Suspense, useState, type FormEvent } from "react";
import { Link } from "react-router";
import { toast } from "sonner";

import { PageHeader, TileTitle } from "@/components/common";
import { PasswordMeter } from "@/components/PasswordMeter";
import { BentoGrid, Tile } from "@/components/Tile";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError } from "@/lib/api";
import { useAuth } from "@/lib/auth";

// Staff only: customers never download it.
const SecondStepSettings = lazy(() => import("@/pages/auth/SecondStep").then((m) => ({ default: m.SecondStepSettings })));

const message = (e: unknown) => (e instanceof ApiError ? e.message : "That did not go through. Try again in a minute.");

export function ProfilePage({ standalone = false }: { standalone?: boolean }) {
  const { user } = useAuth();
  const staff = user?.platform_role === "super_admin";
  return (
    <BentoGrid>
      <div className="md:col-span-12">
        <PageHeader
          eyebrow="Your name and password"
          title="Your profile"
          actions={
            standalone && (
              <Button asChild variant="outline">
                <Link to={staff ? "/admin" : "/"}>{staff ? "Back to the staff console" : "Back"}</Link>
              </Button>
            )
          }
        />
      </div>
      <Details />
      <Password />
      {staff && (
        <Tile aria-labelledby="second-step-h" className="md:col-span-6">
          <TileTitle id="second-step-h">Second step</TileTitle>
          <Suspense fallback={<p className="m-0 text-muted-foreground">Loading…</p>}>
            <SecondStepSettings />
          </Suspense>
        </Tile>
      )}
    </BentoGrid>
  );
}

function Details() {
  const { user, setFullName } = useAuth();
  const qc = useQueryClient();
  const [name, setName] = useState<string | null>(null); // null = as saved
  const shown = name ?? user?.full_name ?? "";
  const save = useMutation({
    mutationFn: () => setFullName(shown.trim()),
    onSuccess: () => {
      setName(null);
      toast.success("Name saved.");
      // Colleagues' lists and reviewer names show it too.
      void qc.invalidateQueries({ queryKey: ["members"] });
      void qc.invalidateQueries({ queryKey: ["approvers"] });
    },
    onError: (e) => toast.error(message(e)),
  });
  const changed = shown.trim() !== "" && shown.trim() !== user?.full_name;
  return (
    <Tile aria-labelledby="details-h" className="md:col-span-6">
      <TileTitle id="details-h">Your details</TileTitle>
      <form
        className="flex flex-col gap-4"
        onSubmit={(e: FormEvent) => {
          e.preventDefault();
          if (changed && !save.isPending) save.mutate();
        }}
      >
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="my-name">Name</Label>
          <Input id="my-name" autoComplete="name" maxLength={255} value={shown} onChange={(e) => setName(e.target.value)} aria-describedby="my-name-help" className="h-11" />
          <p id="my-name-help" className="m-0 text-[13px] text-muted-foreground">
            Your team sees this name. Approval certificates made before keep the name you had then.
          </p>
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="my-email">Email</Label>
          <Input id="my-email" type="email" readOnly value={user?.email ?? ""} aria-describedby="my-email-help" className="h-11 bg-muted text-muted-foreground" />
          <p id="my-email-help" className="m-0 text-[13px] text-muted-foreground">You sign in with this email. It can’t be changed yet.</p>
        </div>
        <Button type="submit" className="self-start" disabled={!changed || save.isPending} loading={save.isPending}>
          Save name
        </Button>
      </form>
    </Tile>
  );
}

function Password() {
  const { user, changePassword } = useAuth();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [again, setAgain] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setError(null);
    if (next.length < 8) return setError("Use at least 8 characters for the new password.");
    if (new TextEncoder().encode(next).length > 72) return setError("That password is too long. Use at most 72 bytes.");
    if (next !== again) return setError("The two new passwords are different. Type the same one twice.");
    if (next === current) return setError("Choose a password that is different from the current one.");
    setBusy(true);
    try {
      await changePassword(current, next);
      setCurrent("");
      setNext("");
      setAgain("");
      toast.success("Password changed. Your other devices were signed out.");
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Tile aria-labelledby="password-h" className="md:col-span-6">
      <TileTitle id="password-h">Password</TileTitle>
      <form className="flex flex-col gap-4" onSubmit={onSubmit} noValidate>
        {error && (
          <Alert variant="destructive" role="alert">
            <AlertDescription>{error}</AlertDescription>
          </Alert>
        )}
        {/* Tells password managers whose password this is. */}
        <input type="hidden" name="username" autoComplete="username" value={user?.email ?? ""} readOnly />
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="current-password">Current password</Label>
          <Input id="current-password" type="password" autoComplete="current-password" required value={current} onChange={(e) => setCurrent(e.target.value)} aria-describedby="current-password-help" className="h-11" />
          <p id="current-password-help" className="m-0 text-[13px] text-muted-foreground">Forgot it? Sign out, then press “Forgot password?” on the sign-in page.</p>
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="new-password">New password</Label>
          <Input id="new-password" type="password" autoComplete="new-password" required value={next} onChange={(e) => setNext(e.target.value)} aria-describedby="new-password-help" className="h-11" />
          <PasswordMeter password={next} />
          <p id="new-password-help" className="m-0 text-[13px] text-muted-foreground">At least 8 characters. Your other devices are signed out when you change it.</p>
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="again-password">Type the new password again</Label>
          <Input id="again-password" type="password" autoComplete="new-password" required value={again} onChange={(e) => setAgain(e.target.value)} className="h-11" />
        </div>
        <Button type="submit" className="self-start" disabled={busy || !current || !next || !again} loading={busy}>
          Change password
        </Button>
      </form>
    </Tile>
  );
}
