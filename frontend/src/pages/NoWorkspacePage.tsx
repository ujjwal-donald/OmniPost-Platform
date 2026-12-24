/**
 * Signed in, but in no workspace: removed from their only team, or a login
 * staff created without one. Every other screen needs a workspace.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";

import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api, ApiError, type Workspace } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { keys } from "@/lib/queries";
import { rememberWorkspace } from "@/lib/workspace";

import { AuthLayout } from "./auth/AuthLayout";

export function NoWorkspacePage() {
  const { user, logout } = useAuth();
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const create = useMutation({
    mutationFn: () => api<Workspace>("/workspaces", { method: "POST", body: { name: name.trim() } }),
    onSuccess: (w) => {
      rememberWorkspace(w.id);
      return qc.invalidateQueries({ queryKey: keys.workspaces() });
    },
  });
  return (
    <AuthLayout>
      <h2 className="text-2xl font-semibold">You’re not in a team yet</h2>
      <p className="text-muted-foreground">
        To join a team, ask its owner to invite <strong className="text-foreground">{user?.email}</strong>, then use the link in the email. If
        you were in a team before, they may have removed you.
      </p>
      <Button variant="outline" onClick={() => void qc.invalidateQueries({ queryKey: keys.workspaces() })}>Check again</Button>
      <form
        className="flex flex-col gap-4 border-t pt-4"
        onSubmit={(e: FormEvent) => {
          e.preventDefault();
          if (name.trim() && !create.isPending) create.mutate();
        }}
      >
        {create.isError && (
          <Alert variant="destructive" role="alert">
            <AlertDescription>{create.error instanceof ApiError ? create.error.message : "Something went wrong. Please try again."}</AlertDescription>
          </Alert>
        )}
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="ws-new">Or start your own workspace</Label>
          <Input id="ws-new" maxLength={255} value={name} onChange={(e) => setName(e.target.value)} placeholder="Your business or agency" className="h-11" />
        </div>
        <Button type="submit" size="lg" disabled={!name.trim() || create.isPending}>
          {create.isPending ? "Creating…" : "Create workspace"}
        </Button>
      </form>
      <div className="flex flex-wrap items-center justify-center gap-2">
        {user?.platform_role === "super_admin" && (
          <Button asChild variant="link" className="text-accent-foreground">
            <Link to="/admin">Staff console</Link>
          </Button>
        )}
        <Button asChild variant="link" className="text-accent-foreground">
          <Link to="/profile">Your profile</Link>
        </Button>
        <Button variant="link" className="text-accent-foreground" onClick={() => void logout()}>Sign out</Button>
      </div>
    </AuthLayout>
  );
}
