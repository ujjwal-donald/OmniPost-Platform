/**
 * The owner or a manager sets how much AI writing one team member may use a
 * month: share the workspace's allowance (no limit of their own), an own
 * monthly limit in tokens, or no AI writing at all. The API checks who may
 * set whose limit; this only offers what it allows.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { PERSONAL_LIMIT_MIN, tokens } from "@/lib/ai";
import { api, ApiError } from "@/lib/api";
import type { AiPerson } from "@/lib/queries";
import { useWorkspace } from "@/lib/workspace";

/** A rough size of one AI request (a real Write with AI used about 1,300). */
const TOKENS_PER_REQUEST = 1_500;

type Choice = "shared" | "own" | "off";

export function AiLimitDialog({ person, onClose }: { person: AiPerson; onClose: () => void }) {
  const qc = useQueryClient();
  const { workspace } = useWorkspace();
  const [choice, setChoice] = useState<Choice>(person.limit_tokens == null ? "shared" : person.limit_tokens === 0 ? "off" : "own");
  const [amount, setAmount] = useState(person.limit_tokens ? String(person.limit_tokens) : "50000");
  const value = Number(amount.replace(/[,\s]/g, ""));
  const amountError =
    choice !== "own" ? "" : !Number.isInteger(value) || value < PERSONAL_LIMIT_MIN ? `Use at least ${tokens(PERSONAL_LIMIT_MIN)} tokens.` : "";

  const save = useMutation({
    mutationFn: () =>
      api<{ message: string }>(`/workspaces/${workspace!.id}/members/${person.user_id}/ai-limit`, {
        method: "PUT",
        body: { tokens_per_month: choice === "shared" ? null : choice === "off" ? 0 : value },
      }),
    onSuccess: (r) => {
      toast.success(r.message);
      qc.invalidateQueries({ queryKey: ["ai-people"] });
      qc.invalidateQueries({ queryKey: ["ai-allowance"] });
      onClose();
    },
    onError: (e) => toast.error(e instanceof ApiError ? e.message : "Couldn’t save."),
  });

  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>AI limit for {person.full_name}</DialogTitle>
          <DialogDescription>
            Used this month: {tokens(person.tokens_used)} tokens. It starts again on the 1st of each month.
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="ai-limit-choice">AI writing for this person</Label>
            <Select value={choice} onValueChange={(v) => setChoice(v as Choice)}>
              <SelectTrigger id="ai-limit-choice" className="h-11">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="shared">Share the workspace allowance</SelectItem>
                <SelectItem value="own">Their own monthly limit</SelectItem>
                <SelectItem value="off">No AI writing</SelectItem>
              </SelectContent>
            </Select>
          </div>
          {choice === "own" && (
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="ai-limit-amount">Tokens a month</Label>
              <Input
                id="ai-limit-amount"
                inputMode="numeric"
                className="h-11"
                value={amount}
                onChange={(e) => setAmount(e.target.value)}
                aria-invalid={!!amountError || undefined}
                aria-describedby="ai-limit-help"
              />
              <span id="ai-limit-help" role="status" className={amountError ? "text-[13px] text-danger" : "text-[13px] text-muted-foreground"}>
                {amountError || `Roughly ${tokens(Math.floor(value / TOKENS_PER_REQUEST))} AI requests a month. The workspace’s own allowance still applies.`}
              </span>
            </div>
          )}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={() => save.mutate()} disabled={!!amountError || save.isPending}>
            Save limit
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
