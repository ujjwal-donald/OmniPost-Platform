import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRef } from "react";
import { toast } from "sonner";

import { SafeImage } from "@/components/SafeImage";
import { Button } from "@/components/ui/button";
import { api, ApiError, type Workspace } from "@/lib/api";
import { keys } from "@/lib/queries";

/** The agency's own logo, printed at the top of monthly reports. */
export function WorkspaceLogo({ workspace, canEdit }: { workspace: Workspace; canEdit: boolean }) {
  const qc = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const change = useMutation({
    mutationFn: (file: File | null) => {
      const path = `/workspaces/${workspace.id}/logo`;
      if (!file) return api<Workspace>(path, { method: "DELETE" });
      const body = new FormData();
      body.append("file", file);
      return api<Workspace>(path, { method: "POST", body });
    },
    onSuccess: (_, file) => {
      toast.success(file ? "Logo updated." : "Logo removed.");
      void qc.invalidateQueries({ queryKey: keys.workspaces() });
      void qc.invalidateQueries({ queryKey: ["report"] });
    },
    onError: (e) => toast.error(e instanceof ApiError ? e.message : "Something went wrong."),
  });

  return (
    <div className="flex flex-wrap items-center justify-between gap-4 rounded-[12px] bg-muted px-4 py-3.5">
      <div className="flex min-w-0 flex-1 basis-56 flex-col gap-1">
        <span className="font-semibold">Your logo</span>
        <span className="text-[13px] text-muted-foreground">
          Printed at the top of monthly reports. {canEdit ? "JPG, PNG, WEBP or GIF." : "Owners and managers can change it."}
        </span>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {workspace.logo_url && (
          <span className="rounded-lg bg-white p-1.5">
            <SafeImage src={workspace.logo_url} alt="Your logo" className="h-9 max-w-28 object-contain" />
          </span>
        )}
        {canEdit && (
          <>
            <Button variant="outline" disabled={change.isPending} onClick={() => input.current?.click()}>
              {change.isPending ? "Saving…" : workspace.logo_url ? "Change logo" : "Add logo"}
            </Button>
            {workspace.logo_url && (
              <Button variant="outline" disabled={change.isPending} onClick={() => change.mutate(null)}>
                Remove logo
              </Button>
            )}
            <input
              ref={input}
              type="file"
              accept="image/jpeg,image/png,image/webp,image/gif"
              className="sr-only"
              tabIndex={-1}
              aria-label="Choose your logo image"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) change.mutate(file);
                e.target.value = "";
              }}
            />
          </>
        )}
      </div>
    </div>
  );
}
