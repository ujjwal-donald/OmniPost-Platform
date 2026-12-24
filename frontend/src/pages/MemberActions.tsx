/**
 * Settings → Team: what the owner can do with one person, shown to the owner
 * only: make them a manager or a member, or take them out of the team.
 * The API checks all of it again (app/api/v1/workspaces.py).
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { api, ApiError, type Schemas } from "@/lib/api";
import { useWorkspace } from "@/lib/workspace";

type Person = Schemas["MemberResponse"];
type Message = Schemas["MessageResponse"];

export function MemberActions({ person }: { person: Person }) {
  const qc = useQueryClient();
  const { workspace } = useWorkspace();
  const [asking, setAsking] = useState<"role" | "remove" | null>(null);
  const isManager = person.role === "admin";
  const path = `/workspaces/${workspace!.id}/members/${person.user_id}`;

  const refresh = () => {
    // The team, who may approve, posts that moved to any manager, invitations and AI use can all change.
    for (const key of ["members", "approvers", "ws-posts", "post", "post-history", "invitations", "ai-people"]) {
      void qc.invalidateQueries({ queryKey: [key] });
    }
  };
  const save = useMutation({
    mutationFn: (what: "role" | "remove") =>
      what === "remove"
        ? api<Message>(path, { method: "DELETE" })
        : api<Message>(path, { method: "PATCH", body: { role: isManager ? "member" : "admin" } }),
    onSuccess: (r) => toast.success(r.message),
    onError: (e) => toast.error(e instanceof ApiError ? e.message : "Something went wrong."),
    onSettled: refresh,
  });

  return (
    <span className="flex gap-1 sm:w-52 sm:justify-end">
      <Button
        variant="outline"
        size="sm"
        disabled={save.isPending}
        onClick={() => setAsking("role")}
        aria-label={isManager ? `Make ${person.full_name} a member` : `Make ${person.full_name} a manager`}
      >
        {isManager ? "Make member" : "Make manager"}
      </Button>
      <Button variant="ghost" size="sm" disabled={save.isPending} onClick={() => setAsking("remove")} aria-label={`Remove ${person.full_name} from the team`}>
        Remove
      </Button>

      <AlertDialog open={asking === "role"} onOpenChange={(o) => !o && setAsking(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              Make {person.full_name} a {isManager ? "member" : "manager"}?
            </AlertDialogTitle>
            <AlertDialogDescription>
              {isManager
                ? "They can still write posts and send them for approval, but no longer approve posts, connect accounts or invite people. Posts waiting for them can then be approved by any manager."
                : "They can then approve posts, connect and disconnect social accounts, manage client contacts and invite members. Only you can add or remove managers."}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction onClick={() => save.mutate("role")}>{isManager ? "Make member" : "Make manager"}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <AlertDialog open={asking === "remove"} onOpenChange={(o) => !o && setAsking(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Remove {person.full_name} from the team?</AlertDialogTitle>
            <AlertDialogDescription>
              They lose access to this workspace right away. The posts they wrote stay, and their scheduled posts still go out.
              {isManager && " Posts waiting for them can then be approved by any manager."} You can invite them again later.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Keep them</AlertDialogCancel>
            <AlertDialogAction onClick={() => save.mutate("remove")}>Remove from team</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </span>
  );
}
