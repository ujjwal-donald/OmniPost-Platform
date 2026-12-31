import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  ArrowRight,
  CalendarClock,
  Check,
  FileCheck,
  Hash,
  ImagePlus,
  LayoutTemplate,
  Lock,
  PenLine,
  Save,
  ShieldCheck,
  Sparkles,
  Stamp,
  Trash2,
  TriangleAlert,
  Undo2,
  type LucideIcon,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";
import { Link, useBlocker, useLocation, useNavigate, useParams, useSearchParams } from "react-router";
import { toast } from "sonner";

import { BrandChoices } from "@/components/BrandPicker";
import { ClientMemoryPanel, KeepAsRule } from "@/components/ClientMemory";
import { StatusBadge } from "@/components/common";
import { SafeImage } from "@/components/SafeImage";
import { BentoGrid, Tile } from "@/components/Tile";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { api, ApiError, type Post } from "@/lib/api";
import { REWRITE_LABEL, type AIUse, type PhotoWarning, type RewriteStyle } from "@/lib/ai";
import { useAuth } from "@/lib/auth";
import { brandColor, brandStyle } from "@/lib/brandColor";
import { useMemoryOn } from "@/lib/clientMemory";
import { daysUntil, formatDuration, humanize, PLATFORMS, platformName, toLocalInputValue, type Platform, type PostFormat } from "@/lib/format";
import { keys, useAccounts, useAiAllowance, useFeatureOff, useMembers, useMyRole, useTemplates, type Template } from "@/lib/queries";
import { cn } from "@/lib/utils";
import { useWorkspace } from "@/lib/workspace";

import { AIHashtagsDialog, AIRewriteDialog, AIWriteDialog, PhotoWarnings } from "./AIDialogs";
import { ApprovalActions, ApprovalRecord, usePostHistory } from "./ApprovalPanel";
import { InstagramFormatPicker, instagramNotice } from "./instagram";
import { CHAR_LIMIT, HashtagInput, limitState, LimitRing, facebookMediaNotice, linkedinMediaNotice, PlatformMark, PlatformPreview, renderPostText, textLength } from "./parts";
import { xMediaNotice } from "./x";
import { PerformanceTile } from "./PerformanceTile";
import { focusPublishPanel, JobsPanel, PublishPanel } from "./PublishPanel";
import { ReviewerDialog, ReviewPanel } from "./ReviewerDialogs";
import { ReviewStudio } from "./ReviewStudio";
import { shortHash } from "./Seal";
import { TemplateBrowserDialog, TemplateFillDialog, type TemplateResult } from "./TemplateDialogs";

type Override = { caption?: string | null; hashtags?: string[] | null; cta?: string | null; format?: PostFormat };
type Form = {
  title: string;
  caption: string;
  hashtags: string[];
  cta: string;
  targets: Partial<Record<Platform, Override>>;
};

/** An override can hold only a format (Instagram Reel) and still use the shared words. */
const hasOwnText = (o: Override | undefined) => !!o && ("caption" in o || "hashtags" in o || "cta" in o);

const EMPTY: Form = { title: "", caption: "", hashtags: [], cta: "", targets: {} };
const LOCKED: Post["status"][] = ["pending_approval", "publishing", "published", "partially_published"];
// Editing these sends the post back to draft (the backend resets them).
const NEEDS_REAPPROVAL: Post["status"][] = ["approved", "scheduled", "failed"];
// The preview and channel cards read left to right in this order. X joins once an account is connected.
const BASE_CHANNELS: Platform[] = ["instagram", "facebook", "linkedin"];
/** Drafts save themselves this long after the last keystroke. */
const AUTOSAVE_MS = 1500;
/** Why AI writing is shown but can't be used now (allowance reasons from the API). */
const AI_BLOCKED: Record<string, string | undefined> = {
  workspace_off: "The workspace owner has switched AI writing off",
  allowance_used: "This month’s AI writing allowance is used up",
  personal_allowance_used: "You’ve used your own AI writing allowance for this month",
  personal_off: "AI writing is switched off for you in this workspace",
};

function formFromPost(p: Post): Form {
  return {
    title: p.title ?? "",
    caption: p.caption,
    hashtags: p.hashtags,
    cta: p.cta ?? "",
    targets: (p.platform_targets ?? {}) as Form["targets"],
  };
}

/** Exactly what the API stores, so "unsaved" means "the server has something different". */
function toPayload(form: Form) {
  const targets: Form["targets"] = {};
  for (const p of PLATFORMS) if (form.targets[p]) targets[p] = form.targets[p];
  return {
    title: form.title.trim() || null,
    caption: form.caption,
    hashtags: form.hashtags,
    cta: form.cta.trim() || null,
    platform_targets: targets,
  };
}

/** JSON with sorted keys: two payloads compare equal whatever order their keys were added in. */
function stableKey(value: unknown): string {
  return JSON.stringify(value, (_k, v: unknown) =>
    v && typeof v === "object" && !Array.isArray(v)
      ? Object.fromEntries(Object.entries(v as Record<string, unknown>).sort(([a], [b]) => a.localeCompare(b)))
      : v,
  );
}
const formKey = (f: Form) => stableKey(toPayload(f));

const languageName = (code: string | undefined) => {
  if (!code) return "";
  try {
    return new Intl.DisplayNames(["en"], { type: "language" }).of(code) ?? code;
  } catch {
    return code;
  }
};

/** "?schedule=2026-11-20T10:00" from a calendar day; "?schedule=1" just means "take me to scheduling". */
function scheduleValue(raw: string | null): string | undefined {
  if (!raw || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(raw)) return undefined;
  const d = new Date(raw);
  return Number.isFinite(d.getTime()) && d.getTime() > Date.now() ? toLocalInputValue(d) : undefined;
}

function Banner({ tone, icon: Icon, children }: { tone: "warning" | "success" | "danger"; icon: LucideIcon; children: ReactNode }) {
  return (
    <div
      className={cn(
        "flex items-start gap-3 rounded-xl border px-4 py-3 text-sm leading-5",
        tone === "warning" && "border-warning-border bg-warning-soft/60",
        tone === "success" && "border-success-border bg-success-soft/60",
        tone === "danger" && "border-danger-border bg-danger-soft/60",
      )}
    >
      <Icon
        className={cn("mt-0.5 size-4 flex-none", tone === "warning" && "text-warning", tone === "success" && "text-success", tone === "danger" && "text-danger")}
        aria-hidden="true"
      />
      <div className="min-w-0 flex-1 text-secondary-foreground">{children}</div>
    </div>
  );
}

function Section({ title, aside, children, id }: { title: string; aside?: ReactNode; children: ReactNode; id: string }) {
  return (
    <section aria-labelledby={id} className="flex flex-col gap-3">
      <div className="flex items-baseline justify-between gap-3">
        <h2 id={id} className="eyebrow m-0 scroll-mt-28">
          {title}
        </h2>
        {aside && <span className="text-xs text-muted-foreground">{aside}</span>}
      </div>
      {children}
    </section>
  );
}

type SaveVars = {
  payload: ReturnType<typeof toPayload>;
  /** Show "Saved." (a deliberate save), not for autosave. */
  announce?: boolean;
  /** Autosave: show failures in the header, not as a toast. */
  quietErrors?: boolean;
  /** The user is leaving: create the draft but don't move to its address. */
  leaving?: boolean;
};

export function PostStudioPage() {
  const { id: rawId } = useParams();
  const isNew = !rawId || rawId === "new";
  const id = isNew ? undefined : rawId;
  const [params, setParams] = useSearchParams();
  const location = useLocation();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { user } = useAuth();
  const { workspace, brands } = useWorkspace();
  const role = useMyRole();
  const accounts = useAccounts();
  const CHANNELS: Platform[] = accounts.data?.some((a) => a.is_active && a.platform === "x") ? [...BASE_CHANNELS, "x"] : BASE_CHANNELS;
  const members = useMembers();

  // A new post that just got its id arrives with the post already in the
  // cache (see `create`), so the editor never flashes skeletons.
  const cached = id ? qc.getQueryData<Post>(keys.post(id)) : undefined;
  const post = useQuery({
    queryKey: keys.post(id),
    queryFn: () => api<Post>(`/posts/${id}`),
    enabled: !isNew,
    // While a post is about to go out, keep its status fresh.
    refetchInterval: (q) => {
      const p = q.state.data;
      if (!p) return false;
      if (p.status === "publishing") return 5000;
      if (p.status === "scheduled" && p.scheduled_at && new Date(p.scheduled_at).getTime() - Date.now() < 120_000) return 5000;
      return false;
    },
  });
  const history = usePostHistory(id);
  const memoryOn = useMemoryOn();

  const brandId = post.data?.brand_id ?? params.get("brand") ?? undefined;
  const brand = brands.find((b) => b.id === brandId);

  // ── Form state ───────────────────────────────────────────────────────
  const [form, setForm] = useState<Form>(() => (cached ? formFromPost(cached) : EMPTY));
  const [baseline, setBaseline] = useState<Form>(() => (cached ? formFromPost(cached) : EMPTY));
  const loadedRef = useRef<string | null>(cached ? `${cached.id}:${cached.updated_at}` : null);
  const dirty = formKey(form) !== formKey(baseline);

  useEffect(() => {
    if (!post.data) return;
    const stamp = `${post.data.id}:${post.data.updated_at}`;
    if (loadedRef.current === stamp) return;
    // Don't overwrite what the user is typing when a background refetch lands.
    if (loadedRef.current?.startsWith(post.data.id) && dirty) return;
    loadedRef.current = stamp;
    const f = formFromPost(post.data);
    setForm(f);
    setBaseline(f);
  }, [post.data, dirty]);

  const status = post.data?.status ?? "draft";
  const editable = isNew || !LOCKED.includes(status);
  const [tab, setTab] = useState<"all" | Platform>("all");
  const [previewTab, setPreviewTab] = useState<Platform>("instagram");
  const [captionError, setCaptionError] = useState<string | null>(null);
  const captionRef = useRef<HTMLTextAreaElement>(null);
  const mediaInputRef = useRef<HTMLInputElement>(null);

  // ── Roles ────────────────────────────────────────────────────────────
  const isAdmin = role === "owner" || role === "admin";
  const isAuthor = post.data?.created_by === user?.id;
  const canManage = isNew || isAuthor || isAdmin;
  // The owner may always approve their own post (recorded as self-approved).
  const selfApprovalBlocked = isAuthor && workspace?.allow_self_approval === false && role !== "owner";
  const canApprove = !!post.data && isAdmin && !selfApprovalBlocked;
  const approveBlockedReason = !isAdmin
    ? "An owner or manager will review it."
    : selfApprovalBlocked
      ? "Someone else must approve your post."
      : null;

  // ── Saving ───────────────────────────────────────────────────────────
  // Refs, so the debounce timer and the leave guard always see the latest values.
  const createdIdRef = useRef<string | null>(null);
  const postIdRef = useRef<string | undefined>(undefined);
  postIdRef.current = id ?? createdIdRef.current ?? undefined;
  const formRef = useRef(form);
  formRef.current = form;
  const statusRef = useRef(status);
  statusRef.current = status;
  const lastSentRef = useRef<string | null>(null);
  const creatingRef = useRef<Promise<Post> | null>(null);
  const skipBlockRef = useRef(false);
  const [autosaveError, setAutosaveError] = useState<string | null>(null);

  const errorText = (e: unknown) => (e instanceof ApiError ? e.message : "Something went wrong.");
  const onError = (e: unknown) => toast.error(errorText(e));
  const invalidate = (postId: string | undefined) => {
    qc.invalidateQueries({ queryKey: keys.post(postId) });
    qc.invalidateQueries({ queryKey: ["ws-posts"] });
    qc.invalidateQueries({ queryKey: ["calendar"] });
  };

  const create = useMutation({
    mutationFn: (v: SaveVars) => api<Post>(`/brands/${brandId}/posts`, { method: "POST", body: v.payload }),
    onSuccess: (p, v) => {
      createdIdRef.current = p.id;
      // Seed the cache first: the editor at /posts/:id renders this at once.
      qc.setQueryData(keys.post(p.id), p);
      loadedRef.current = `${p.id}:${p.updated_at}`;
      // Only the baseline moves: anything typed while this was saving stays on screen.
      setBaseline(formFromPost(p));
      setAutosaveError(null);
      qc.invalidateQueries({ queryKey: ["ws-posts"] });
      if (v.announce) toast.success("Draft saved.");
      if (!v.leaving) {
        skipBlockRef.current = true;
        // Same screen, now with an address you can come back to.
        navigate(`/posts/${p.id}`, { replace: true, state: { keepScreenFrom: location.pathname } });
      }
    },
    onError: (e, v) => (v.quietErrors ? setAutosaveError(errorText(e)) : onError(e)),
  });
  const save = useMutation({
    mutationFn: (v: SaveVars & { postId: string }) => api<Post>(`/posts/${v.postId}`, { method: "PATCH", body: v.payload }),
    onSuccess: (p, v) => {
      const wasApproved = NEEDS_REAPPROVAL.includes(statusRef.current);
      qc.setQueryData(keys.post(p.id), p);
      loadedRef.current = `${p.id}:${p.updated_at}`;
      setBaseline(formFromPost(p));
      setAutosaveError(null);
      if (v.announce) toast.success(wasApproved ? "Saved. It needs approval again." : "Saved.");
      invalidate(p.id);
      qc.invalidateQueries({ queryKey: keys.history(p.id) });
    },
    onError: (e, v) => (v.quietErrors ? setAutosaveError(errorText(e)) : onError(e)),
  });
  const saving = create.isPending || save.isPending;

  /** Save what's on screen (creating the draft if needed). Resolves to the saved post, or null if it failed. */
  async function persist(opts: Omit<SaveVars, "payload"> = {}): Promise<Post | null> {
    const text = toPayload(formRef.current);
    lastSentRef.current = stableKey(text);
    // AI suggestions whose text is in this save: the server marks the post AI-assisted.
    const aiIds = [...aiIdsRef.current];
    const payload = aiIds.length ? { ...text, ai_generation_ids: aiIds } : text;
    const sent = () => aiIds.forEach((x) => aiIdsRef.current.delete(x));
    try {
      if (!postIdRef.current) {
        if (creatingRef.current) {
          await creatingRef.current; // a draft is already being created: wait, then save into it
        } else {
          const pending = create.mutateAsync({ ...opts, payload });
          creatingRef.current = pending;
          try {
            const created = await pending;
            sent();
            return created;
          } finally {
            creatingRef.current = null;
          }
        }
      }
      const saved = await save.mutateAsync({ ...opts, payload, postId: postIdRef.current! });
      sent();
      return saved;
    } catch {
      return null;
    }
  }

  // Drafts (and new posts with something in them) save themselves. Approved
  // or scheduled posts never do: saving those sends them back for approval.
  const hasContent = !!(form.caption.trim() || form.title.trim() || form.hashtags.length || form.cta.trim());
  const autosaves = editable && (isNew ? hasContent : status === "draft");
  useEffect(() => {
    if (!autosaves || !dirty || saving) return;
    if (formKey(form) === lastSentRef.current) return; // this exact text already failed once; wait for a change
    const t = window.setTimeout(() => void persist({ quietErrors: true }), AUTOSAVE_MS);
    return () => window.clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- persist reads refs
  }, [form, autosaves, dirty, saving]);

  // ── Leaving with unsaved edits ───────────────────────────────────────
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  const editableRef = useRef(editable);
  editableRef.current = editable;
  const blocker = useBlocker(
    ({ currentLocation, nextLocation }) =>
      !skipBlockRef.current && editableRef.current && dirtyRef.current && currentLocation.pathname !== nextLocation.pathname,
  );
  const [leaveOpen, setLeaveOpen] = useState(false);
  const handlingBlock = useRef(false);
  useEffect(() => {
    if (blocker.state !== "blocked" || handlingBlock.current) return;
    handlingBlock.current = true;
    if (autosaves) {
      // A draft: save it and go. Only ask if the save fails.
      void persist({ quietErrors: true, leaving: true }).then((p) => {
        handlingBlock.current = false;
        if (p) blocker.proceed?.();
        else setLeaveOpen(true);
      });
    } else {
      handlingBlock.current = false;
      setLeaveOpen(true);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- runs when a navigation is blocked
  }, [blocker.state]);
  useEffect(() => {
    skipBlockRef.current = false;
  }, [location.pathname]);
  // Closing the tab or reloading: the browser's own "Leave site?" prompt.
  useEffect(() => {
    if (!dirty || !editable) return;
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty, editable]);

  // ── Send for approval ────────────────────────────────────────────────
  // Submitting goes through the reviewer picker (docs/client_approval_link_plan.md §5).
  const [submitOpen, setSubmitOpen] = useState(false);
  const [preparingSend, setPreparingSend] = useState(false);
  function focusCaption() {
    setTab("all");
    window.setTimeout(() => {
      captionRef.current?.focus();
      captionRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
    }, 30);
  }
  async function onSend() {
    if (!form.caption.trim()) {
      setCaptionError("Write a caption first — it’s what the reviewer approves.");
      focusCaption();
      return;
    }
    if (dirty || !postIdRef.current) {
      setPreparingSend(true);
      const saved = await persist();
      setPreparingSend(false);
      if (!saved) return;
    }
    setSubmitOpen(true);
  }

  const remove = useMutation({
    mutationFn: () => api(`/posts/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      toast.success("Post deleted.");
      qc.invalidateQueries({ queryKey: ["ws-posts"] });
      skipBlockRef.current = true;
      navigate("/posts");
    },
    onError,
  });

  const [confirmReapproval, setConfirmReapproval] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  function onSave() {
    if (NEEDS_REAPPROVAL.includes(status)) setConfirmReapproval(true);
    else void persist({ announce: true });
  }

  // ── Templates ────────────────────────────────────────────────────────
  const [browseOpen, setBrowseOpen] = useState(false);
  const [filling, setFilling] = useState<Template | null>(null);
  const templatesOff = useFeatureOff("caption_templates");
  const suggestions = useTemplates({ industry: brand?.industry ?? undefined });
  const templateParam = params.get("template");
  const fromLink = useTemplates({});
  useEffect(() => {
    if (!templateParam || !fromLink.data || !brand) return;
    const t = fromLink.data.items.find((x) => x.id === templateParam);
    if (t) setFilling(t);
    params.delete("template");
    setParams(params, { replace: true });
  }, [templateParam, fromLink.data, brand, params, setParams]);

  // ── AI writing ───────────────────────────────────────────────────────
  const aiAllowance = useAiAllowance();
  // Shown when it can be used, or when an allowance stops it (then disabled, with the reason).
  const aiBlocked = AI_BLOCKED[aiAllowance.data?.reason ?? ""];
  const aiShown = !!aiAllowance.data && (aiAllowance.data.available || !!aiBlocked);
  const aiUsedUp = !!aiBlocked;
  const aiIdsRef = useRef<Set<string>>(new Set());
  const [aiWriteOpen, setAiWriteOpen] = useState(false);
  const [rewriteStyle, setRewriteStyle] = useState<RewriteStyle | null>(null);
  const [aiTagsOpen, setAiTagsOpen] = useState(false);
  // What the AI last said about each photo it looked at. Gone with the photo, or on the next visit.
  const [photoWarnings, setPhotoWarnings] = useState<PhotoWarning[]>([]);
  const rewriteStyles: RewriteStyle[] = ["shorter", "friendlier", "more_formal", ...(brand && brand.language !== "en" ? (["brand_language"] as const) : [])];

  function applyAI(u: AIUse) {
    aiIdsRef.current.add(u.generationId);
    setForm((f) => ({
      ...f,
      caption: u.caption ?? f.caption,
      hashtags: u.hashtags ? [...new Map([...f.hashtags, ...u.hashtags].map((h) => [h.toLowerCase(), h])).values()].slice(0, 30) : f.hashtags,
      cta: f.cta || u.cta || "",
    }));
    setCaptionError(null);
    setAiWriteOpen(false);
    setRewriteStyle(null);
    setAiTagsOpen(false);
    toast.success("Added. Read it through and edit it before you send it for approval.");
  }

  function applyTemplate(r: TemplateResult) {
    setForm((f) => ({
      ...f,
      caption: r.caption,
      hashtags: [...new Set([...f.hashtags, ...r.hashtags])].slice(0, 30),
      cta: f.cta || r.cta || "",
    }));
    setCaptionError(null);
    setFilling(null);
    setBrowseOpen(false);
  }

  // ── "Schedule" links land here with ?schedule=… ──────────────────────
  const [initialWhen] = useState(() => scheduleValue(params.get("schedule")));
  const wantSchedule = useRef(params.has("schedule"));
  useEffect(() => {
    if (!params.has("schedule")) return;
    params.delete("schedule");
    setParams(params, { replace: true });
  }, [params, setParams]);

  // ── Per-platform text ────────────────────────────────────────────────
  const override = tab === "all" ? undefined : form.targets[tab];
  function setOverride(p: Platform, next: Override | undefined) {
    setForm((f) => {
      const targets = { ...f.targets };
      if (next) targets[p] = next;
      else delete targets[p];
      return { ...f, targets };
    });
  }
  const formatOf = (p: Platform): PostFormat => form.targets[p]?.format ?? "feed";
  function setInstagramFormat(format: PostFormat) {
    const text: Override = { ...form.targets.instagram };
    delete text.format;
    const next: Override = format === "feed" ? text : { ...text, format };
    setOverride("instagram", Object.keys(next).length ? next : undefined);
    setPreviewTab("instagram");
  }
  /** Own words on or off, keeping the format. */
  function setOwnText(p: Platform, on: boolean) {
    const format = form.targets[p]?.format;
    const next: Override = { ...(format ? { format } : {}), ...(on ? { caption: form.caption, hashtags: form.hashtags } : {}) };
    setOverride(p, Object.keys(next).length ? next : undefined);
  }
  const shown = (p: Platform) => {
    const o = form.targets[p];
    return {
      caption: o?.caption ?? form.caption,
      hashtags: o?.hashtags ?? form.hashtags,
      cta: o && "cta" in o ? o.cta : form.cta || null,
    };
  };
  const lengthOn = (p: Platform) => {
    if (formatOf(p) === "story") return 0; // Stories have no caption
    const s = shown(p);
    return textLength(renderPostText(s.caption, s.hashtags, s.cta, p), p);
  };
  const previewPlatform: Platform = tab === "all" ? previewTab : tab;

  const expiring = (accounts.data ?? []).filter((a) => {
    const d = daysUntil(a.token_expires_at);
    return a.is_active && (a.needs_reauth || (d !== null && d <= 7));
  });

  const media = useMemo(() => [...(post.data?.media ?? [])].sort((a, b) => a.sort_order - b.sort_order), [post.data?.media]);
  const firstImage = media.find((m) => m.media_type !== "video")?.media_url;
  const imageUrls = useMemo(() => media.filter((m) => m.media_type !== "video").map((m) => m.media_url), [media]);
  const aiPhotos = useMemo(
    () => media.filter((m) => m.media_type !== "video").map((m) => ({ id: m.id, url: m.media_url, alt: m.alt_text ?? "" })),
    [media],
  );
  const igFormat = formatOf("instagram");
  const igNotice = useMemo(() => instagramNotice(media, igFormat), [media, igFormat]);
  const linkedinNotice = useMemo(() => linkedinMediaNotice(media), [media]);

  const p = post.data;
  const showPublish = !!p && status === "approved";
  // Arrived from a "Schedule" button: go straight to the scheduling panel.
  useEffect(() => {
    if (!showPublish || !wantSchedule.current) return;
    wantSchedule.current = false;
    window.setTimeout(focusPublishPanel, 50);
  }, [showPublish]);

  /** A pre-publish check asked for a fix: take the user to that part of the post. */
  function goFix(target: "photos" | "caption" | "format") {
    if (target === "caption") return focusCaption();
    setTab("all");
    if (target === "format") {
      const picker = document.getElementById("ig-format");
      picker?.scrollIntoView({ behavior: "smooth", block: "center" });
      picker?.querySelector<HTMLInputElement>("input:checked")?.focus({ preventScroll: true });
      return;
    }
    document.getElementById("media-h")?.scrollIntoView({ behavior: "smooth", block: "center" });
    // Opening the file picker must happen inside the click, so this stays synchronous.
    mediaInputRef.current?.click();
  }

  /** The draft's id, creating the draft first when a photo is added to a brand-new post. */
  async function ensurePostId(): Promise<string | null> {
    if (postIdRef.current) return postIdRef.current;
    const saved = await persist();
    return saved?.id ?? null;
  }

  // ── Render ───────────────────────────────────────────────────────────
  if (!isNew && post.isLoading) {
    return (
      <BentoGrid>
        <Skeleton className="h-16 md:col-span-12" />
        <Skeleton className="h-[480px] md:col-span-7" />
        <Skeleton className="h-[480px] md:col-span-5" />
      </BentoGrid>
    );
  }
  if (!isNew && post.isError) {
    return (
      <BentoGrid>
        <Tile className="items-center text-center md:col-span-12">
          <h1 className="m-0 text-lg font-semibold">We couldn’t open this post</h1>
          <p className="m-0 text-muted-foreground">It may have been deleted, or it belongs to another workspace.</p>
          <Button asChild variant="outline">
            <Link to="/posts">Back to posts</Link>
          </Button>
        </Tile>
      </BentoGrid>
    );
  }
  if (isNew && !brand) {
    const template = params.get("template");
    return (
      <BentoGrid>
        <Tile className="mx-auto w-full max-w-lg md:col-span-12">
          <div className="flex flex-col gap-1">
            <h1 className="m-0 text-xl font-semibold">Which brand is this post for?</h1>
            <p className="m-0 text-muted-foreground">Pick one to start writing. Its tone and audience shape the templates you see.</p>
          </div>
          {brands.length > 0 ? (
            <BrandChoices onPick={(b) => navigate(`/posts/new?brand=${b.id}${template ? `&template=${template}` : ""}`, { replace: true })} />
          ) : (
            <Button asChild className="self-start">
              <Link to="/brands">Add your first brand</Link>
            </Button>
          )}
        </Tile>
      </BentoGrid>
    );
  }

  const latest = history.data?.[0];
  const changesRequested = status === "draft" && latest?.action === "rejected" ? latest : undefined;
  const title = form.title || (isNew ? "New post" : "Untitled post");
  const sealedHash = p && status !== "draft" ? p.content_hash : null;
  const meta = [brand?.name, languageName(brand?.language), brand?.target_audience].filter(Boolean);
  const captionLength = lengthOn(previewPlatform);
  const showJobs = p && ["scheduled", "publishing", "published", "partially_published", "failed"].includes(status);
  const canSend = isNew || status === "draft";

  const publishPanel = showPublish && <PublishPanel post={p} brand={brand} onFix={goFix} initialWhen={initialWhen} />;
  const mediaSection = (
    <MediaSection post={p} media={media} editable={editable} inputRef={mediaInputRef} ensurePostId={ensurePostId} creating={create.isPending} />
  );

  // Waiting for approval: the post is locked, so show the Approval Studio review layout instead of the editor.
  const reviewMode = !!p && status === "pending_approval";

  return (
    <div className={cn("flex flex-col", !reviewMode && "lg:h-svh")}>
      {reviewMode ? (
        <ReviewStudio
          post={p}
          brand={brand}
          brandColor={brandColor(brand)}
          brandStyle={brandStyle(brand)}
          channels={CHANNELS}
          previewPlatform={previewPlatform}
          onPreview={setPreviewTab}
          shown={shown}
          lengthOn={lengthOn}
          imageUrl={firstImage}
          imageUrls={imageUrls}
          linkedinNotice={linkedinNotice}
          media={media}
          format={formatOf(previewPlatform)}
          authorName={members.data?.find((m) => m.user_id === p.created_by)?.full_name}
          submitted={history.data?.find((h) => h.action === "submitted")}
          expiring={expiring}
          canApprove={canApprove}
          canManage={canManage}
          approveBlockedReason={approveBlockedReason}
          onDelete={() => setConfirmDelete(true)}
        />
      ) : (
      <>
      {/* ── Header: where you are, the seal, status, actions ─────── */}
      <header className="sticky top-14 z-20 flex min-h-16 flex-none flex-wrap items-center gap-x-6 gap-y-3 border-b bg-surface-subtle px-4 py-3 sm:px-6 md:top-0">
        <div className="flex min-w-0 flex-1 items-center gap-4">
          <nav aria-label="Breadcrumb" className="flex min-w-0 items-center gap-2 text-sm text-muted-foreground">
            <span className="hidden truncate sm:inline">{brand?.name ?? "—"}</span>
            <span aria-hidden="true" className="hidden sm:inline">/</span>
            <Link to="/posts" className="text-muted-foreground no-underline hover:text-foreground">
              Posts
            </Link>
            <span aria-hidden="true">/</span>
            <span aria-current="page" className="truncate text-foreground">
              {title}
            </span>
          </nav>
          {p && (
            <Tooltip>
              <TooltipTrigger asChild>
                <span tabIndex={0} className="hidden h-7 flex-none items-center gap-2 rounded-md border bg-background px-2 font-mono text-xs text-secondary-foreground md:flex">
                  <Stamp className="size-3.5 text-indigo-400" aria-hidden="true" />
                  <span className="text-foreground">v{p.version_number}</span>
                  <span aria-hidden="true" className="text-muted-foreground">·</span>
                  <span className="num">{sealedHash ? shortHash(sealedHash) : "not sealed"}</span>
                </span>
              </TooltipTrigger>
              <TooltipContent side="bottom" className="max-w-64 leading-5">
                The seal is a fingerprint of the caption, hashtags, call to action, media and per-channel wording. Approval is tied to it, and
                publishing checks it again.
              </TooltipContent>
            </Tooltip>
          )}
        </div>

        <div className="flex items-center gap-3" role="status">
          {p && <StatusBadge status={status} />}
          {p?.ai_assisted && (
            <span
              title="Text from the AI writer was saved into this post. It shows on the approval certificate."
              className="inline-flex h-7 items-center gap-1.5 rounded-full border px-3 text-xs font-medium whitespace-nowrap text-secondary-foreground"
            >
              <Sparkles className="size-3.5" aria-hidden="true" /> AI-assisted
            </span>
          )}
          <SaveState saving={saving} error={autosaveError} dirty={dirty} autosaves={autosaves} saved={!!postIdRef.current} onRetry={() => void persist()} />
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {isNew && !postIdRef.current && (
            <Button variant="outline" onClick={() => void persist({ announce: true })} disabled={saving}>
              <Save aria-hidden="true" /> {saving ? "Saving…" : "Save draft"}
            </Button>
          )}
          {!isNew && editable && !autosaves && dirty && (
            <Button variant="outline" onClick={onSave} disabled={saving}>
              <Save aria-hidden="true" /> {saving ? "Saving…" : "Save changes"}
            </Button>
          )}
          {canSend && (
            <Button className="btn-depth" onClick={() => void onSend()} disabled={preparingSend}>
              <FileCheck aria-hidden="true" /> {preparingSend ? "Saving…" : "Send for approval"}
            </Button>
          )}
          {p && status === "pending_approval" && (
            <ApprovalActions post={p} canApprove={canApprove} canManage={canManage} approveBlockedReason={approveBlockedReason} />
          )}
          {showPublish && (
            <Button className="btn-depth" onClick={focusPublishPanel}>
              <CalendarClock aria-hidden="true" /> Schedule
            </Button>
          )}
          {p && canManage && status !== "publishing" && (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button variant="ghost" size="icon" aria-label="Delete post" onClick={() => setConfirmDelete(true)}>
                  <Trash2 aria-hidden="true" />
                </Button>
              </TooltipTrigger>
              <TooltipContent side="bottom">Delete post</TooltipContent>
            </Tooltip>
          )}
        </div>
      </header>

      <div className="flex flex-1 flex-col lg:min-h-0 lg:flex-row">
        {/* ── Composer ──────────────────────────────────────────── */}
        <section aria-label="Write the post" className="relative border-b lg:w-[55%] lg:overflow-x-hidden lg:overflow-y-auto lg:border-r lg:border-b-0">
          <div className="mx-auto flex w-full max-w-3xl flex-col gap-8 px-4 py-8 sm:px-6">
            <div className="flex flex-col gap-4">
              <div className="flex flex-wrap items-start justify-between gap-4">
                <div className="min-w-0">
                  <h1 className="m-0 font-display text-[30px] leading-tight font-medium sm:text-[36px]">{title}</h1>
                  <p className="m-0 mt-1 text-sm text-muted-foreground">
                    <span aria-hidden="true" className="mr-2 inline-block size-2 rounded-full align-middle" style={{ background: brandColor(brand) }} />
                    {meta.join(" · ")}
                  </p>
                </div>
                {brand?.tone_of_voice && (
                  <span className="flex h-8 flex-none items-center gap-2 rounded-lg border bg-card px-3 text-xs text-secondary-foreground">
                    <span className="text-muted-foreground">Tone</span>
                    {brand.tone_of_voice}
                  </span>
                )}
              </div>

              {status === "pending_approval" && (
                <Banner tone="warning" icon={Lock}>
                  <span className="text-foreground">Version {p?.version_number} is locked while it waits for approval,</span> so the approver sees
                  exactly what will be posted.{canManage ? " Withdraw it to make changes." : ""}
                </Banner>
              )}
              {(status === "approved" || status === "scheduled") && (
                <Banner tone="success" icon={ShieldCheck}>
                  <span className="text-foreground">This version is approved and sealed.</span> Any edit sends it back for approval
                  {status === "scheduled" ? " and cancels the schedule" : ""}.
                </Banner>
              )}
              {status === "failed" && (
                <Banner tone="danger" icon={TriangleAlert}>
                  To post it unchanged, use “Try again”. If you edit it, it goes back for approval.
                </Banner>
              )}
              {changesRequested && (
                <Banner tone="warning" icon={Undo2}>
                  <span className="text-foreground">{changesRequested.approval_link_id
                      ? `${changesRequested.actor_name ?? "The client"} (client)`
                      : (members.data?.find((m) => m.user_id === changesRequested.user_id)?.full_name ?? "A reviewer")}{" "}
                    asked for changes.
                  </span>
                  {changesRequested.rejection_reason && (
                    <blockquote className="m-0 mt-2 border-l-2 border-warning-border pl-3">{changesRequested.rejection_reason}</blockquote>
                  )}
                  <span className="mt-2 block">Edit the post, then send it for approval again.</span>
                  {memoryOn && brand && changesRequested.rejection_reason && (
                    <KeepAsRule
                      brand={brand}
                      source={{
                        logId: changesRequested.id,
                        words: changesRequested.rejection_reason,
                        saidBy: changesRequested.actor_name ?? members.data?.find((m) => m.user_id === changesRequested.user_id)?.full_name ?? null,
                        at: changesRequested.created_at,
                      }}
                    />
                  )}
                </Banner>
              )}
              {expiring.length > 0 && (
                <Banner tone="warning" icon={TriangleAlert}>
                  <span className="text-foreground">{expiring.map((a) => platformName(a.platform)).join(", ")} needs a refresh.</span> After that,
                  scheduled posts can’t go out. <Link to="/accounts">Refresh now</Link>
                </Banner>
              )}
            </div>

            {/* Channels: live length per platform; tap one to give it its own wording */}
            <Section id="channels-h" title="Channels" aside="Tap a channel to give it its own wording">
              <div className={cn("grid grid-cols-1 gap-3", CHANNELS.length > 3 ? "sm:grid-cols-2" : "sm:grid-cols-3")}>
                {CHANNELS.map((pl) => {
                  const len = lengthOn(pl);
                  const limit = CHAR_LIMIT[pl]!;
                  const state =
                    pl === "instagram" && igNotice && p
                      ? { tone: "near" as const, label: igNotice.label }
                      : (pl === "facebook" && facebookMediaNotice(media)) || (pl === "x" && xMediaNotice(media))
                        ? { tone: "near" as const, label: "Check media" }
                        : formatOf(pl) === "story"
                          ? { tone: "ok" as const, label: "No caption" }
                          : limitState(len, limit);
                  const selected = tab === pl;
                  return (
                    <button
                      key={pl}
                      type="button"
                      aria-pressed={selected}
                      onClick={() => {
                        setTab(selected ? "all" : pl);
                        setPreviewTab(pl);
                      }}
                      className={cn(
                        "flex flex-col gap-3 rounded-xl border p-3 text-left transition-colors duration-150",
                        selected ? "border-primary/60 bg-accent/70" : "bg-card hover:bg-surface-hover",
                      )}
                    >
                      <span className="flex items-center justify-between gap-2">
                        <span className="flex min-w-0 items-center gap-2 text-sm">
                          <PlatformMark platform={pl} />
                          <span className="truncate">{platformName(pl)}</span>
                        </span>
                        <span className={cn("flex-none text-xs", state.tone === "over" ? "text-danger" : state.tone === "near" ? "text-warning" : "text-success")}>
                          {state.label}
                        </span>
                      </span>
                      <span className="flex items-center justify-between gap-2 text-xs">
                        <span className="num flex items-center gap-2 font-mono text-secondary-foreground">
                          <LimitRing length={len} limit={limit} />
                          {len.toLocaleString()}
                          <span className="text-muted-foreground">/ {limit >= 10_000 ? `${Math.round(limit / 1000)}k` : limit.toLocaleString()}</span>
                        </span>
                        <span className="text-muted-foreground">{formatOf(pl) === "story" ? "Story" : `${formatOf(pl) === "reel" ? "Reel · " : ""}${hasOwnText(form.targets[pl]) ? "Own text" : "Shared"}`}</span>
                      </span>
                    </button>
                  );
                })}
              </div>
              <InstagramFormatPicker value={igFormat} notice={p ? igNotice : undefined} disabled={!editable} onChange={setInstagramFormat} />
            </Section>

            {memoryOn && brand && editable && <ClientMemoryPanel key={brand.id} brand={brand} postId={id} />}

            {tab === "all" ? (
              <>
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor="title">Title (only your team sees this)</Label>
                  <Input id="title" maxLength={255} value={form.title} disabled={!editable} onChange={(e) => setForm({ ...form, title: e.target.value })} className="h-11 bg-card" />
                </div>

                <Section id="caption-h" title="Caption" aside="Shared by every channel without its own wording">
                  <div
                    className={cn(
                      "rounded-xl border bg-card transition-colors duration-150 focus-within:border-primary/60",
                      captionError && "border-danger focus-within:border-danger",
                    )}
                  >
                    <div className="flex h-11 items-center justify-between gap-2 border-b px-2">
                      {templatesOff ? (
                        <span />
                      ) : (
                        <Button variant="ghost" size="sm" className="text-secondary-foreground" disabled={!editable} onClick={() => setBrowseOpen(true)}>
                          <LayoutTemplate aria-hidden="true" /> Smart Template
                        </Button>
                      )}
                      {aiShown && (
                        <span className="flex items-center gap-1">
                          {aiBlocked && <span className="sr-only">{aiBlocked}.</span>}
                          <Button
                            variant="ghost"
                            size="sm"
                            className="text-secondary-foreground"
                            disabled={!editable || aiUsedUp || !brand}
                            title={aiBlocked}
                            onClick={() => setAiWriteOpen(true)}
                          >
                            <Sparkles aria-hidden="true" /> Write with AI
                          </Button>
                          <DropdownMenu>
                            <DropdownMenuTrigger asChild>
                              <Button
                                variant="ghost"
                                size="sm"
                                className="text-secondary-foreground"
                                disabled={!editable || aiUsedUp || !brand || !form.caption.trim()}
                                title={!form.caption.trim() ? "Write or pick a caption first" : undefined}
                              >
                                <PenLine aria-hidden="true" /> Rewrite
                              </Button>
                            </DropdownMenuTrigger>
                            <DropdownMenuContent align="end">
                              {rewriteStyles.map((st) => (
                                <DropdownMenuItem key={st} onSelect={() => setRewriteStyle(st)}>
                                  {REWRITE_LABEL[st]}
                                </DropdownMenuItem>
                              ))}
                            </DropdownMenuContent>
                          </DropdownMenu>
                        </span>
                      )}
                    </div>
                    <textarea
                      id="caption"
                      ref={captionRef}
                      aria-labelledby="caption-h"
                      aria-invalid={captionError ? true : undefined}
                      aria-describedby={captionError ? "caption-error" : undefined}
                      rows={6}
                      value={form.caption}
                      disabled={!editable}
                      onChange={(e) => {
                        setForm({ ...form, caption: e.target.value });
                        if (captionError) setCaptionError(null);
                      }}
                      placeholder="What do you want to say?"
                      className="block w-full resize-y bg-transparent px-4 py-3 text-[15px] leading-6 outline-none placeholder:text-muted-foreground disabled:cursor-not-allowed disabled:opacity-80"
                    />
                    <div className="flex h-9 items-center justify-between border-t px-4 font-mono text-xs text-muted-foreground">
                      <span className="num">{form.caption.trim() ? form.caption.trim().split(/\s+/).length : 0} words</span>
                      <span className="num">
                        <span className="text-secondary-foreground">{captionLength.toLocaleString()}</span> characters on {platformName(previewPlatform)}
                      </span>
                    </div>
                  </div>
                  {captionError && (
                    <p id="caption-error" role="alert" className="m-0 text-sm text-danger">
                      {captionError}
                    </p>
                  )}
                </Section>
              </>
            ) : (
              <Section id="own-h" title={`${platformName(tab)} wording`}>
                <div className="flex items-center justify-between gap-4 rounded-xl border bg-card px-4 py-3">
                  <span>
                    <span className="block text-sm">Use different text for {platformName(tab)}</span>
                    <span className="block text-[13px] text-muted-foreground">Off: {platformName(tab)} gets the shared text.</span>
                  </span>
                  <Switch
                    checked={hasOwnText(override)}
                    disabled={!editable}
                    onCheckedChange={(on) => setOwnText(tab, on)}
                    aria-label={`Use different text for ${platformName(tab)}`}
                  />
                </div>
                {formatOf(tab) === "story" && <p className="m-0 text-[13px] text-muted-foreground">Stories have no caption, so these words aren’t posted.</p>}
                {override && hasOwnText(override) && (
                  <>
                    <div className="flex flex-col gap-1.5">
                      <Label htmlFor="o-caption">{platformName(tab)} caption</Label>
                      <textarea
                        id="o-caption"
                        rows={6}
                        value={override.caption ?? ""}
                        disabled={!editable}
                        onChange={(e) => setOverride(tab, { ...override, caption: e.target.value })}
                        className="block w-full resize-y rounded-xl border bg-card px-4 py-3 text-[15px] leading-6 outline-none focus:border-primary/60 disabled:cursor-not-allowed"
                      />
                    </div>
                    <div className="flex flex-col gap-1.5">
                      <Label htmlFor="o-hashtags">{platformName(tab)} hashtags</Label>
                      <HashtagInput id="o-hashtags" value={override.hashtags ?? []} disabled={!editable} onChange={(h) => setOverride(tab, { ...override, hashtags: h })} />
                    </div>
                  </>
                )}
                <Button variant="ghost" size="sm" className="self-start text-secondary-foreground" onClick={() => setTab("all")}>
                  <ArrowLeft aria-hidden="true" /> Back to the shared text
                </Button>
              </Section>
            )}

            {/* Photos right after the words: usually the first thing a business has ready. */}
            {mediaSection}
            <PhotoWarnings warnings={photoWarnings} photoIds={aiPhotos.map((x) => x.id)} />

            {tab === "all" && (
              <>
                <div className="flex flex-col gap-1.5">
                  <div className="flex items-center justify-between gap-2">
                    <Label htmlFor="hashtags">Hashtags</Label>
                    {aiShown && editable && (
                      <Button variant="ghost" size="sm" className="text-secondary-foreground" disabled={aiUsedUp || !brand || !form.caption.trim()} onClick={() => setAiTagsOpen(true)}>
                        <Hash aria-hidden="true" /> Suggest hashtags
                      </Button>
                    )}
                  </div>
                  <HashtagInput id="hashtags" value={form.hashtags} disabled={!editable} onChange={(h) => setForm({ ...form, hashtags: h })} />
                  <span className="num text-xs text-muted-foreground">{form.hashtags.length} of 30</span>
                </div>
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor="cta">Button text (call to action)</Label>
                  <Input id="cta" maxLength={255} value={form.cta} disabled={!editable} onChange={(e) => setForm({ ...form, cta: e.target.value })} className="h-11 bg-card" placeholder="e.g. Book your seat" />
                </div>
              </>
            )}

            {editable && !templatesOff && (
              <Section
                id="tpl-h"
                title="Start from a template"
                aside={brand?.industry ? `Smart Templates for ${humanize(brand.industry).toLowerCase()}` : "Smart Templates"}
              >
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                  {(suggestions.data?.items ?? []).slice(0, 4).map((t) => (
                    <button
                      key={t.id}
                      type="button"
                      onClick={() => setFilling(t)}
                      className="rounded-lg border bg-card px-3 py-2 text-left transition-colors duration-150 hover:bg-surface-hover"
                    >
                      <span className="block text-sm">{t.title}</span>
                      <span className="block text-xs text-muted-foreground">{humanize(t.category)}</span>
                    </button>
                  ))}
                </div>
                <button type="button" className="self-start text-[13px] font-medium text-accent-foreground" onClick={() => setBrowseOpen(true)}>
                  Browse all templates <ArrowRight className="inline size-3.5" aria-hidden="true" />
                </button>
              </Section>
            )}
          </div>
        </section>

        {/* ── Preview, publishing, approval record ──────────────── */}
        {/* An approved post's next step is scheduling: on narrow screens this column comes first. */}
        <section aria-label="Preview and approval" className={cn("relative bg-surface-subtle lg:w-[45%] lg:overflow-x-hidden lg:overflow-y-auto", showPublish && "max-lg:order-first")}>
          <div className="mx-auto flex w-full max-w-xl flex-col gap-8 px-4 py-8 sm:px-6">
            {publishPanel}

            {/* Four channels fill the row: the label then moves below them instead of being squashed. */}
            <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
              <div role="tablist" aria-label="Preview channel" className="flex items-center gap-1 rounded-xl border bg-background p-1">
                {CHANNELS.map((pl) => (
                  <button
                    key={pl}
                    type="button"
                    role="tab"
                    aria-selected={previewPlatform === pl}
                    onClick={() => {
                      setPreviewTab(pl);
                      if (tab !== "all") setTab(pl);
                    }}
                    className={cn(
                      "flex h-8 items-center gap-2 rounded-lg px-3 text-sm transition-colors duration-150",
                      previewPlatform === pl ? "bg-surface-active text-foreground shadow-[inset_0_1px_0_rgb(255_255_255/0.06)]" : "text-muted-foreground hover:text-foreground",
                    )}
                  >
                    <PlatformMark platform={pl} size="sm" />
                    {/* Icon only on a phone and in the narrow two-column layout, but the tab is still named for screen readers. */}
                    <span className="sr-only sm:not-sr-only lg:sr-only xl:not-sr-only">{platformName(pl)}</span>
                  </button>
                ))}
              </div>
              <span className="font-mono text-xs whitespace-nowrap text-muted-foreground">{status === "published" ? "Published" : "Not published yet"}</span>
            </div>

            {/* The moment: the post as followers will see it, lit by its own photo */}
            <div className="relative isolate py-4">
              {/* Keyed by the photo: a new photo fades its glow in (motion item 11) */}
              <div
                key={firstImage ?? "none"}
                aria-hidden="true"
                className="preview-glow pointer-events-none absolute -inset-x-16 -inset-y-12 -z-10 animate-in fade-in transition-opacity duration-500 ease-(--ease-out)"
                style={{ opacity: previewPlatform === "linkedin" ? 0.3 : 1 }}
              >
                <SafeImage src={firstImage} alt="" className="size-full object-cover opacity-90" style={{ filter: "blur(56px) saturate(1.8) brightness(1.45)" }} />
                <div className="absolute inset-[18%] rounded-full opacity-40" style={{ background: brandColor(brand), filter: "blur(48px)" }} />
              </div>
              <PlatformPreview
                platform={previewPlatform}
                accountName={brand?.name ?? "Your brand"}
                brandStyle={brandStyle(brand)}
                imageUrl={firstImage}
                imageUrls={imageUrls}
                media={media}
                format={formatOf(previewPlatform)}
                linkedinNotice={linkedinNotice}
                {...shown(previewPlatform)}
              />
            </div>

            {showJobs && <JobsPanel post={p} />}
            {showJobs && <PerformanceTile postId={p.id} />}
            {p && <ReviewPanel post={p} brandName={brand?.name ?? "—"} canManage={canManage} />}
            {p && <ApprovalRecord post={p} brandName={brand?.name ?? "—"} imageUrl={firstImage} />}
          </div>
        </section>
      </div>
      </>
      )}

      {p && <ReviewerDialog post={p} brandName={brand?.name ?? "—"} mode="submit" open={submitOpen} onOpenChange={setSubmitOpen} />}
      <TemplateBrowserDialog open={browseOpen} industry={brand?.industry} onClose={() => setBrowseOpen(false)} onPick={(t) => setFilling(t)} />
      <TemplateFillDialog key={filling?.id ?? "none"} template={filling} brand={brand} onClose={() => setFilling(null)} onUse={applyTemplate} />
      {aiShown && (
        <>
          <AIWriteDialog open={aiWriteOpen} brand={brand} photos={aiPhotos} onClose={() => setAiWriteOpen(false)} onUse={applyAI} onPhotosChecked={(ids, found) => setPhotoWarnings((was) => [...was.filter((w) => !ids.includes(w.media_id)), ...found])} />
          <AIRewriteDialog style={rewriteStyle} brand={brand} caption={form.caption} hashtags={form.hashtags} cta={form.cta} onClose={() => setRewriteStyle(null)} onUse={applyAI} />
          <AIHashtagsDialog open={aiTagsOpen} brand={brand} caption={form.caption} current={form.hashtags} onClose={() => setAiTagsOpen(false)} onUse={applyAI} />
        </>
      )}

      <AlertDialog open={confirmReapproval} onOpenChange={setConfirmReapproval}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Save and send back for approval?</AlertDialogTitle>
            <AlertDialogDescription>
              {status === "failed"
                ? "Saving a change moves this post back to draft. Someone will need to approve the new version before it can be posted."
                : `This post is ${status === "scheduled" ? "scheduled" : "approved"}. Saving a change moves it back to draft${
                    status === "scheduled" ? " and cancels the schedule" : ""
                  }. Someone will need to approve it again.`}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Keep editing</AlertDialogCancel>
            <AlertDialogAction onClick={() => void persist({ announce: true })}>Save anyway</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <AlertDialog
        open={leaveOpen}
        onOpenChange={(open) => {
          if (open) return;
          setLeaveOpen(false);
          if (blocker.state === "blocked") blocker.reset?.();
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Leave without saving?</AlertDialogTitle>
            <AlertDialogDescription>
              {autosaves
                ? `We couldn’t save your latest changes${autosaveError ? ` (${autosaveError})` : ""}. If you leave now, they’re lost.`
                : "Your changes to this post aren’t saved. If you leave now, they’re lost. To keep them, stay and press “Save changes”."}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Keep editing</AlertDialogCancel>
            <AlertDialogAction
              className="bg-destructive text-white hover:bg-destructive/90"
              onClick={() => {
                setLeaveOpen(false);
                skipBlockRef.current = true;
                blocker.proceed?.();
              }}
            >
              Leave without saving
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <AlertDialog open={confirmDelete} onOpenChange={setConfirmDelete}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete this post?</AlertDialogTitle>
            <AlertDialogDescription>
              {status === "scheduled" ? "Its schedule is cancelled too. " : ""}This can’t be undone. Posts already live on social media are not
              removed from there.
              {memoryOn && history.data?.some((h) => h.action === "rejected") && " Comments about it leave the client memory too. Saved rules stay."}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction className="bg-destructive text-white hover:bg-destructive/90" onClick={() => remove.mutate()}>
              Delete post
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}

/** "Saving…", "Saved", "Unsaved changes" or "Couldn't save · Try again", next to the status. */
function SaveState({
  saving,
  error,
  dirty,
  autosaves,
  saved,
  onRetry,
}: {
  saving: boolean;
  error: string | null;
  dirty: boolean;
  autosaves: boolean;
  saved: boolean;
  onRetry: () => void;
}) {
  if (saving) return <span className="text-xs text-muted-foreground">Saving…</span>;
  if (error && dirty)
    return (
      <span className="flex items-center gap-2 text-xs text-danger">
        Couldn’t save.
        <button type="button" onClick={onRetry} className="font-semibold underline underline-offset-4">
          Try again
        </button>
      </span>
    );
  if (dirty) return <span className="text-xs text-muted-foreground">Unsaved changes</span>;
  if (autosaves && saved)
    return (
      <span className="flex items-center gap-1 text-xs text-muted-foreground">
        <Check className="size-3.5" aria-hidden="true" /> Saved
      </span>
    );
  return null;
}

/** Photos and videos: upload, reorder (carousel order), remove. */
function MediaSection({
  post,
  media,
  editable,
  inputRef,
  ensurePostId,
  creating,
}: {
  post: Post | undefined;
  media: Post["media"];
  editable: boolean;
  inputRef: RefObject<HTMLInputElement | null>;
  /** Creates the draft first when a photo is added to a brand-new post. */
  ensurePostId: () => Promise<string | null>;
  creating: boolean;
}) {
  const qc = useQueryClient();
  // Videos are a plan feature; photos are always allowed.
  const videoOff = useFeatureOff("video_uploads");

  const refresh = (postId: string | undefined) => {
    qc.invalidateQueries({ queryKey: keys.post(postId) });
    qc.invalidateQueries({ queryKey: ["ws-posts"] });
  };
  const onError = (e: unknown) => toast.error(e instanceof ApiError ? e.message : "Something went wrong.");

  // Adding, removing or moving a photo changes what was approved: the server moves
  // an approved, scheduled or failed post back to draft (and cancels its schedule).
  // Ask first, exactly like saving a text change does.
  const resetsApproval = !!post && NEEDS_REAPPROVAL.includes(post.status);
  const [pending, setPending] = useState<{ kind: "add"; file: File } | { kind: "remove"; id: string } | { kind: "move"; ids: string[] } | null>(null);
  const afterChange = (done: string, postId: string | undefined) => {
    toast.success(resetsApproval ? `${done} It needs approval again.` : done);
    refresh(postId);
  };

  const upload = useMutation({
    mutationFn: async (file: File) => {
      const postId = post?.id ?? (await ensurePostId());
      if (!postId) throw new Error("not-saved");
      const fd = new FormData();
      fd.append("file", file);
      fd.append("post_id", postId);
      await api(`/media/upload`, { method: "POST", body: fd });
      return postId;
    },
    onSuccess: (postId) => afterChange("Photo added.", postId),
    // "not-saved": creating the draft failed and already said why.
    onError: (e) => (e instanceof Error && e.message === "not-saved" ? undefined : onError(e)),
  });
  const removeMedia = useMutation({
    mutationFn: (mediaId: string) => api(`/media/${mediaId}`, { method: "DELETE" }),
    onSuccess: () => afterChange("Photo removed.", post?.id),
    onError,
  });
  const busy = upload.isPending || removeMedia.isPending || creating;

  function addFile(file: File) {
    if (videoOff && file.type.startsWith("video/")) {
      toast.error("Videos aren’t in your plan. Add a photo instead.");
      return;
    }
    if (resetsApproval) setPending({ kind: "add", file });
    else upload.mutate(file);
  }
  function removeFile(id: string) {
    if (resetsApproval) setPending({ kind: "remove", id });
    else removeMedia.mutate(id);
  }
  function confirmPending() {
    if (pending?.kind === "add") upload.mutate(pending.file);
    else if (pending?.kind === "remove") removeMedia.mutate(pending.id);
    else if (pending?.kind === "move") reorder.mutate(pending.ids);
    setPending(null);
  }
  const reorder = useMutation({
    mutationFn: (ids: string[]) => api(`/media/reorder`, { method: "PATCH", body: { post_id: post!.id, media_ids: ids } }),
    onSuccess: () => (resetsApproval ? afterChange("Order changed.", post?.id) : refresh(post?.id)),
    onError,
  });

  function move(index: number, delta: number) {
    const ids = media.map((m) => m.id);
    const [moved] = ids.splice(index, 1);
    ids.splice(index + delta, 0, moved!);
    if (resetsApproval) setPending({ kind: "move", ids });
    else reorder.mutate(ids);
  }

  return (
    <Section id="media-h" title="Photos and videos" aside={`${media.length} of 10`}>
      <ul className="m-0 grid grid-cols-2 gap-3 p-0 sm:grid-cols-4">
        {media.map((m, i) => (
          <li key={m.id} className="group relative list-none overflow-hidden rounded-xl border bg-card">
            {m.media_type === "video" ? (
              <video src={m.media_url} className="aspect-square w-full bg-background object-cover" muted />
            ) : (
              <SafeImage retry src={m.media_url} alt={m.alt_text ?? ""} className="aspect-square w-full object-cover" />
            )}
            <span className="absolute top-2 left-2 rounded-md bg-black/70 px-1.5 font-mono text-[11px] text-white">
              {i + 1}
              {i === 0 && media.length > 1 && " · Cover"}
            </span>
            {m.duration_seconds != null && (
              <span className="num absolute top-2 right-2 rounded-md bg-black/70 px-1.5 font-mono text-[11px] text-white">
                <span className="sr-only">Length </span>
                {formatDuration(m.duration_seconds)}
              </span>
            )}
            {editable && (
              <div className="flex justify-center gap-1 border-t p-1">
                <Button variant="ghost" size="icon" className="size-8" aria-label="Move earlier" disabled={i === 0 || reorder.isPending} onClick={() => move(i, -1)}>
                  <ArrowLeft aria-hidden="true" />
                </Button>
                <Button variant="ghost" size="icon" className="size-8" aria-label="Move later" disabled={i === media.length - 1 || reorder.isPending} onClick={() => move(i, 1)}>
                  <ArrowRight aria-hidden="true" />
                </Button>
                <Button variant="ghost" size="icon" className="size-8 hover:text-danger" aria-label="Remove photo" disabled={busy} onClick={() => removeFile(m.id)}>
                  <Trash2 aria-hidden="true" />
                </Button>
              </div>
            )}
          </li>
        ))}
        {editable && media.length < 10 && (
          <li className="list-none">
            <button
              type="button"
              onClick={() => inputRef.current?.click()}
              disabled={busy}
              className="flex aspect-square w-full flex-col items-center justify-center gap-2 rounded-xl border border-dashed bg-card text-[13px] text-muted-foreground transition-colors duration-150 hover:border-primary/60 hover:text-foreground"
            >
              <ImagePlus className="size-5" strokeWidth={1.5} aria-hidden="true" />
              {upload.isPending ? "Uploading…" : "Add photo"}
            </button>
            <input
              ref={inputRef}
              type="file"
              accept={videoOff ? "image/jpeg,image/png,image/webp,image/gif" : "image/jpeg,image/png,image/webp,image/gif,video/mp4,video/quicktime,video/webm"}
              className="sr-only"
              aria-label={videoOff ? "Choose a photo" : "Choose a photo or video"}
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) addFile(f);
                e.target.value = "";
              }}
            />
          </li>
        )}
      </ul>
      <p className="m-0 text-xs leading-5 text-muted-foreground">
        {videoOff
          ? "JPG, PNG, WEBP or GIF up to 25 MB (videos aren’t in your plan). "
          : "JPG, PNG, WEBP or GIF up to 25 MB; MP4, MOV or WEBM up to 100 MB. "}
        Location data is removed from photos. Several files go to Instagram as a carousel, in this order. LinkedIn shows every photo (JPG, PNG or
        GIF){videoOff ? "" : " but not video yet"}. Facebook takes up to 10 photos, or one video on its own.
      </p>
      {post && (
        <AlertDialog open={pending !== null} onOpenChange={(open) => !open && setPending(null)}>
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>{pending?.kind === "add" ? "Add this file" : pending?.kind === "move" ? "Change the order" : "Remove this file"} and send back for approval?</AlertDialogTitle>
              <AlertDialogDescription>
                {post.status === "failed" ? "This version was approved." : `This post is ${post.status}.`} Changing its photos or their order moves it back to draft
                {post.status === "scheduled" ? " and cancels the schedule" : ""}. Someone will need to approve it again.
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel>Keep it as it is</AlertDialogCancel>
              <AlertDialogAction onClick={confirmPending}>{pending?.kind === "add" ? "Add anyway" : pending?.kind === "move" ? "Change anyway" : "Remove anyway"}</AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      )}
    </Section>
  );
}
