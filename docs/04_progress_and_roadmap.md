# 4. Progress and roadmap

As of 10 December 2026.

## 4.1 What we have done so far

| Date | Milestone |
|---|---|
| 3 Nov 2026 | Backend foundation: FastAPI app, security layer, 13-table database schema with its first migration, Celery workers, platform adapters for Facebook, Instagram and LinkedIn |
| 4 Nov 2026 | Security and correctness review; fixes for approval integrity, worker safety (no double-posting) and input validation |
| 4 Nov 2026 | Closed every remaining Phase 1 backend gap: per-platform content overrides, pre-publish validation, carousel reorder, brand logo upload, usage summary, workspace-wide post list, self-approval setting, demo seed data |
| 5 Nov 2026 | Integration tests for the full publishing journey and every retry safety rule; backend architecture documentation. Frontend screens for posts and publishing under way |
| 6 Nov 2026 | Per-user light / dark theme preference, saved to the account and restored at every sign-in. System design document. Post Studio design approved with the owner (obsidian + indigo palette) |
| 6–7 Nov 2026 | Whole web app converted to the owner's design: dark by default, icon-rail navigation, rebuilt Post Studio (live per-platform previews, limit rings, approval seal and printable approval certificate). Full journey verified in the browser: write → approve → publish to test accounts |
| 9–16 Nov 2026 | Staff console and admin API (plans, per-customer features, usage limits); password setting; phone-layout improvements; approver picker and client approval through a link without signing in; one-click Docker setup for the whole project |
| 19 Nov 2026 | Product audit fixes: security headers and sessions, safer publishing and retries, production server setup (`deploy/`) with HTTPS, restricted database logins and daily backups, optional error reporting, CI checks |
| 21 Nov 2026 | UX audit fixes. Web app and staff console redesigned: labelled sidebar, new Home, Approval Studio |
| 24 Nov 2026 | Approval deadlines, reminders and escalation; approval certificate v2 with a public page to check it; outgoing email and "Forgot password?"; alerts for failed posts |
| 25–26 Nov 2026 | Browser tests (Playwright) for the main journey, every main and public page, accounts and the staff console |
| 30 Nov 2026 | LinkedIn posts with one photo or 2–20 photos (tested with test accounts and a faked LinkedIn API only) |
| 1–5 Dec 2026 | Team invitations by email; a page for people who are in no team |
| 9–10 Dec 2026 | Public website with a contact form and Terms consent at sign-up; nightly usage check and a staff Alerts page; the web app hides or locks what a plan doesn't include; accessibility pass (axe) kept as a browser test; Facebook and Instagram refuse video before publishing; [known limitations](../known_limitations.md) and [test summary](../test_summary.md) |

### Phase 1 scope — status

| Owner's MVP area | Backend | Web app |
|---|---|---|
| Web application: sign-in, protected workspace | ✅ Done | ✅ Done: sign-in, register, forgot password, silent session refresh, sidebar, brand switcher, light/dark |
| Brand setup (name, industry, audience, tone, language, logo) | ✅ Done | ✅ Done: list, add, edit, logo, remove |
| Content studio | ✅ Done with **Smart Templates** + manual editing (AI is Phase 2) | ✅ Done: Post Studio, Smart Templates with fill-in blanks, live previews |
| Visual content: upload, carousel order, preview text | ✅ Done (upload only; no AI image generation) | ✅ Done: upload, reorder, remove |
| Platform-specific content and validation | ✅ Done | ✅ Done: own wording per channel, limit rings, pre-publish check per account |
| Approval workflow (submit, approve, reject, withdraw, history) | ✅ Done, with content-fingerprint lock | ✅ Done: approval record with seal, approval certificate (print / PDF) |
| Publishing: connect accounts, schedule, publish now, retry, per-account status | ✅ Done (Facebook + Instagram via Meta login; LinkedIn adapter built for text and photos, connect flow pending) | ✅ Done with test accounts; real Meta connect needs the client's Meta app |
| Content calendar | ✅ Done | ✅ Done: month view, unscheduled list |
| Usage tracking | ✅ Done (AI usage slot reserved) | ✅ Done: 30-day usage in Settings, counts on Home |
| Demo and deployment | 🟡 Docker setup, demo seed and production server setup done; hosted review environment not yet set up | 🟡 Runs locally; hosting not set up |

### Also built in November

Staff console; client approval links; approval deadlines, reminders and escalation (a post is never approved automatically); approval certificates with a public check page; outgoing email and password reset (no email provider connected yet); alerts for failed posts.

### How it is tested

**431 automated backend tests** (191 unit, 240 database integration). Results and gaps: [test_summary.md](../test_summary.md).

- **Unit tests** — password and token handling, content fingerprint, request validation, platform rules (character limits, media requirements), worker safety guards, deadlines, email, LinkedIn uploads.
- **Integration tests** — run the real API and the real publishing worker against a dedicated test database built from the real migrations. They cover the full create → approve → schedule → publish journey, retry rules, client links, deadlines, certificates, email and the admin API.

**Browser tests** (Playwright, `frontend/e2e`): 35 tests per browser on Chrome, Firefox, Safari's engine, an Android and an iPhone screen, including an automated accessibility check. On 10 December: Chrome 35 passed; Android 30 passed and 5 skipped on purpose (tests that change platform-wide settings or need a desktop width run in Chrome only). Real phones and Macs have not been tested.

## 4.2 Known limitations (Phase 1)

The full, current list is [known_limitations.md](../known_limitations.md). In short:

- **No AI generation yet.** Smart Templates and manual editing stand in; the database already reserves a slot for AI usage.
- **Facebook:** text or a single image. **Instagram:** single image only (no carousel, Reels or Stories yet), business account linked to a Facebook Page, and media must be on S3/R2 storage because Meta downloads images by URL. **LinkedIn:** text, one photo, or 2–20 photos (JPG, PNG or GIF, from S3/R2 storage; no video). Demo/mock only until the LinkedIn connect flow is added; photo posting has not been run against real LinkedIn, and the LinkedIn API version setting is unconfirmed.
- Instagram allows 100 API posts per account per 24 hours.
- Meta tokens expire after about 60 days; the system warns 7 days ahead and the user reconnects.
- **Email:** nothing is sent for real until an email provider is connected.
- **Photo order** is not part of the approval fingerprint: reordering the photos of an approved or scheduled post does not reset its approval, so they can be published in an order the approver did not see.
- Removing members and changing roles can be done only by platform staff, not yet by a workspace's owner. Profile editing is not available yet.
- The local setup is for development and review. The production setup in `deploy/` (including backups) has not been deployed yet.

## 4.3 What is required next

### To finish Phase 1

| Item | Who / what is needed |
|---|---|
| **Polish:** checks on real phones and with a screen reader (the automated accessibility pass is done) | Us |
| **Email provider** and a verified sending address | Provider choice and account |
| **Meta developer app** with a business-verified test Page and Instagram business account, to prove real Facebook and Instagram publishing | Client's Meta Business account access |
| **LinkedIn decision:** add the LinkedIn connect flow (~1.5 days), then a first check of photo posts against real LinkedIn, if the client's LinkedIn developer app is approved for the Community Management API; otherwise LinkedIn stays mock-only for Phase 1 | Client's LinkedIn developer app |
| **Hosted review environment** — recommended: Railway or Render (API, worker, scheduler, managed PostgreSQL and Redis) + Cloudflare R2 for media | Hosting choice and account |
| End-to-end test pass on the hosted environment (the demo script, known-limitations list and test summary are written) | Us |

### Phase 2 and later

| Area | Planned work |
|---|---|
| **AI content** | Generate and edit captions, hashtags, CTAs and post ideas from the brand profile; AI image generation; usage counted per generation for credits. AI output always goes through the same approval workflow — it cannot bypass it. |
| **Richer publishing** | Instagram carousels, Reels and Stories; Facebook posts with several photos; video publishing |
| **Team administration** | Changing an email address. Done: invitations by email; the owner removes people and changes roles; a profile page for your own name and password (24 December 2026) |
| **Workflow** | Multi-level approvals, bulk scheduling, comments on posts |
| **Insights** | Built, waiting for Meta's approval (24 December 2026): numbers per post, Analytics page, numbers in the monthly report. Later: LinkedIn and X numbers, followers, calendar analytics |
| **Billing** | Charging for plans, and credits built on the existing usage log |
| **Production readiness** | Tested backup restore, monitoring and alerting, encrypted connections to the database and Redis, private storage bucket, load testing |
