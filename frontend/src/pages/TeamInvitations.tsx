/**
 * Settings → Team: inviting people by email, and the invitations still waiting.
 * The link goes to the invited person's inbox only; it is never shown here.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";

import { InlineLoadError } from "@/components/common";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter,
  AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { api, ApiError, type Schemas } from "@/lib/api";
import { formatDate, ROLE_LABEL } from "@/lib/format";
import { keys } from "@/lib/queries";
import { useWorkspace } from "@/lib/workspace";

type List = Schemas["InvitationList"];
type Row = Schemas["InvitationRow"];
type Message = Schemas["MessageResponse"];

const onError = (e: unknown) => toast.error(e instanceof ApiError ? e.message : "Something went wrong.");
const days = (hours: number) => (hours % 24 === 0 && hours > 24 ? `${hours / 24} days` : `${hours} hours`);

export function TeamInvitations({ isOwner }: { isOwner: boolean }) {
  const { workspace } = useWorkspace();
  const key = ["invitations", workspace?.id];
  const list = useQuery({
    queryKey: key,
    queryFn: () => api<List>(`/workspaces/${workspace!.id}/invitations`),
    enabled: !!workspace,
    // While an email is on its way, keep its state fresh.
    refetchInterval: (q) => (q.state.data?.items.some((i) => i.status === "waiting" && i.delivery === "sending") ? 5000 : false),
  });

  if (list.isLoading) return <Skeleton className="h-24" />;
  if (list.isError || !list.data) return <InlineLoadError what="invitations" onRetry={() => void list.refetch()} />;
  const d = list.data;
  return (
    <>
      {d.items.length > 0 && <Waiting rows={d.items} emailOn={d.email_enabled} queryKey={key} />}
      {d.email_enabled ? (
        <AddPerson
          key="invite"
          isOwner={isOwner}
          label="Invite someone by email"
          placeholder="name@company.com"
          button="Send invitation"
          path="invitations"
          help={`They get an email with a link that works for ${days(d.expires_in_hours)}. A new person chooses a name and password there, and joins your team directly.`}
        />
      ) : d.direct_add_allowed ? (
        <AddPerson
          key="add"
          isOwner={isOwner}
          label="Add someone by email"
          placeholder="They need an account first"
          button="Add to team"
          path="members"
          help="Email isn’t set up on this server yet, so invitations can’t be sent. The person needs to sign up first."
        />
      ) : (
        <p className="m-0 border-t pt-4 text-[13px] text-muted-foreground">
          Email isn’t set up on this server yet, so invitations can’t be sent. Ask our support team to add people for now.
        </p>
      )}
    </>
  );
}

function AddPerson({ isOwner, label, placeholder, button, path, help }: {
  isOwner: boolean; label: string; placeholder: string; button: string; path: "invitations" | "members"; help: string;
}) {
  const qc = useQueryClient();
  const { workspace } = useWorkspace();
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<"member" | "admin">("member");
  const add = useMutation({
    mutationFn: () => api<Message>(`/workspaces/${workspace!.id}/${path}`, { method: "POST", body: { email: email.trim(), role } }),
    onSuccess: (r) => {
      toast.success(r.message);
      setEmail("");
      setRole("member");
      qc.invalidateQueries({ queryKey: ["invitations", workspace?.id] });
      qc.invalidateQueries({ queryKey: keys.members(workspace?.id) });
      qc.invalidateQueries({ queryKey: keys.workspaces() }); // self-approval may have switched off
    },
    onError,
  });
  function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (email.trim() && !add.isPending) add.mutate();
  }
  return (
    <form onSubmit={onSubmit} className="flex flex-wrap items-end gap-3 border-t pt-4">
      <div className="flex min-w-60 flex-1 flex-col gap-1.5">
        <Label htmlFor="m-email">{label}</Label>
        <Input id="m-email" type="email" maxLength={255} autoComplete="off" value={email} onChange={(e) => setEmail(e.target.value)} placeholder={placeholder} className="h-11" />
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="m-role">Role</Label>
        <Select value={role} onValueChange={(v) => setRole(v as "member" | "admin")}>
          <SelectTrigger id="m-role" className="h-11 w-36">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="member">{ROLE_LABEL.member}</SelectItem>
            {isOwner && <SelectItem value="admin">{ROLE_LABEL.admin}</SelectItem>}
          </SelectContent>
        </Select>
      </div>
      <Button type="submit" disabled={!email.trim() || add.isPending}>
        {add.isPending ? "Sending…" : button}
      </Button>
      <p className="m-0 w-full text-xs text-muted-foreground">
        {help} Members write posts. Managers also approve posts and connect accounts
        {isOwner ? "." : "; only the owner can add a manager."}
      </p>
    </form>
  );
}

function state(r: Row): { text: string; bad: boolean } {
  if (r.status === "declined") return { text: "Declined", bad: false };
  if (r.status === "expired") return { text: "Expired", bad: true };
  if (r.delivery === "failed") return { text: "Email couldn’t be sent", bad: true };
  if (r.delivery === "sending") return { text: "Sending the email…", bad: false };
  return { text: `Email sent. Works until ${formatDate(r.expires_at)}`, bad: false };
}

function Waiting({ rows, emailOn, queryKey }: { rows: Row[]; emailOn: boolean; queryKey: unknown[] }) {
  const qc = useQueryClient();
  const { workspace } = useWorkspace();
  const [toCancel, setToCancel] = useState<Row | null>(null);
  const done = (r: Message) => {
    toast.success(r.message);
    qc.invalidateQueries({ queryKey });
  };
  const failed = (e: unknown) => {
    onError(e);
    qc.invalidateQueries({ queryKey }); // they may have joined meanwhile
    qc.invalidateQueries({ queryKey: keys.members(workspace?.id) });
  };
  const base = `/workspaces/${workspace!.id}/invitations`;
  const resend = useMutation({
    mutationFn: (id: string) => api<Message>(`${base}/${id}/resend`, { method: "POST" }),
    onSuccess: done,
    onError: failed,
  });
  const cancel = useMutation({
    mutationFn: (id: string) => api<Message>(`${base}/${id}`, { method: "DELETE" }),
    onSuccess: done,
    onError: failed,
  });
  const busy = resend.isPending || cancel.isPending;
  return (
    <section aria-labelledby="waiting-h" className="flex flex-col border-t pt-4">
      <h3 id="waiting-h" className="m-0 text-sm font-semibold">Invitations</h3>
      <ul className="m-0 flex flex-col p-0">
        {rows.map((r) => {
          const s = state(r);
          return (
            <li key={r.id} className="flex list-none flex-wrap items-center gap-x-3 gap-y-1 border-b py-3 last:border-b-0">
              <div className="flex min-w-0 flex-1 basis-56 flex-col">
                <span className="truncate font-semibold">{r.email}</span>
                <span className={s.bad ? "text-[13px] text-danger" : "text-[13px] text-muted-foreground"}>
                  {s.text}
                  {r.invited_by ? ` · invited by ${r.invited_by}` : ""}
                </span>
              </div>
              <span className="rounded-full bg-secondary px-2.5 py-0.5 text-xs font-semibold text-secondary-foreground">{ROLE_LABEL[r.role] ?? r.role}</span>
              {r.can_manage && (
                <span className="flex gap-1">
                  {r.status !== "declined" && emailOn && (
                    <Button variant="outline" size="sm" disabled={busy} onClick={() => resend.mutate(r.id)} aria-label={`Send the invitation to ${r.email} again`}>
                      Resend
                    </Button>
                  )}
                  <Button
                    variant="ghost"
                    size="sm"
                    disabled={busy}
                    onClick={() => (r.status === "waiting" ? setToCancel(r) : cancel.mutate(r.id))}
                    aria-label={r.status === "waiting" ? `Cancel the invitation to ${r.email}` : `Remove ${r.email} from the list`}
                  >
                    {r.status === "waiting" ? "Cancel" : "Remove"}
                  </Button>
                </span>
              )}
            </li>
          );
        })}
      </ul>
      <AlertDialog open={!!toCancel} onOpenChange={(o) => !o && setToCancel(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Cancel the invitation to {toCancel?.email}?</AlertDialogTitle>
            <AlertDialogDescription>The link in their email stops working. You can invite them again later.</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Keep it</AlertDialogCancel>
            <AlertDialogAction onClick={() => toCancel && cancel.mutate(toCancel.id)}>Cancel invitation</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </section>
  );
}
