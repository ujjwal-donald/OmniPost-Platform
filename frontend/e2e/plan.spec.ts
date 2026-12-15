/**
 * A smaller plan: what the plan doesn't include is hidden or locked with a
 * "See your plan" note, never offered and then refused. The API is the gate
 * (backend tests); these check the screens follow it.
 */
import { expect, test } from "@playwright/test";

import { newAccount, newBrandAndPost, open, setFeature, signIn, watchErrors } from "./helpers";

const NOT_AVAILABLE = /isn.t available on this workspace right now/;

test("switched-off features are hidden or locked, and the app notices a change while open", async ({ page, request, isMobile }) => {
  test.slow();
  const errors = watchErrors(page);
  const a = await newAccount(request, "Small Plan");
  const { brandId, postId } = await newBrandAndPost(request, a);
  const headers = { Authorization: `Bearer ${a.token}` };
  const account = await request.post(`/api/v1/social/workspaces/${a.workspaceId}/connect/mock`, {
    headers, data: { platform: "facebook", account_name: "Sunrise test page", platform_account_id: `mock-${Date.now().toString(36)}` },
  });
  expect(account.status(), await account.text()).toBe(201);
  expect((await request.post(`/api/v1/posts/${postId}/submit`, { headers })).status()).toBe(200);
  expect((await request.post(`/api/v1/posts/${postId}/approve`, { headers })).status()).toBe(200);

  // On a phone, Templates sits in the bottom bar's "More" menu.
  const templatesLink = page.getByRole("link", { name: "Templates", exact: true }).or(page.getByRole("menuitem", { name: "Templates" }));
  const openMenu = async () => {
    if (isMobile) await page.getByRole("button", { name: "More" }).click();
  };
  const closeMenu = async () => {
    if (isMobile) await page.keyboard.press("Escape");
  };

  // Templates are switched off while the app is open: the first refusal makes it re-read the plan.
  await signIn(page, a);
  await openMenu();
  await expect(templatesLink.first()).toBeVisible();
  setFeature(a.workspaceId, "caption_templates", "off");
  await templatesLink.first().click();
  await expect(page.getByText(NOT_AVAILABLE)).toBeVisible();
  await openMenu();
  await expect(templatesLink).toHaveCount(0);
  await closeMenu();

  for (const key of ["scheduling", "video_uploads", "client_approval_links", "approval_workflow"]) setFeature(a.workspaceId, key, "off");

  await open(page, "/");
  await expect(page.getByRole("heading", { name: /Your Studio/ }).first()).toBeVisible();
  await expect(page.getByRole("link", { name: "Use a template" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Stuck for an Idea?" })).toHaveCount(0);

  // Approved post: no scheduling, posting now is the main button.
  await open(page, `/posts/${postId}`);
  await expect(page.getByRole("button", { name: "Post right now" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Schedule post" })).toHaveCount(0);
  await expect(page.getByText(/Scheduling for a later time isn.t available/)).toBeVisible();

  // New post: no template picker, photos only.
  await open(page, `/posts/new?brand=${brandId}`);
  await expect(page.getByRole("heading", { name: "Caption" }).first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Smart Template" })).toHaveCount(0);
  await expect(page.getByLabel("Choose a photo", { exact: true })).toHaveAttribute("accept", "image/jpeg,image/png,image/webp,image/gif");
  await expect(page.getByText(/videos aren.t in your plan/)).toBeVisible();

  // Settings: the plan lists what's missing; the two-person rule can't be required.
  await open(page, "/settings");
  const self = page.getByRole("switch", { name: "Authors can approve their own posts" });
  await expect(self).toBeChecked();
  await expect(self).toBeDisabled();
  await expect(page.getByText(/Requiring a second person to approve isn.t available/)).toBeVisible();
  await expect(page.getByLabel("Client links expire after")).toHaveCount(0);
  const plan = page.locator("#plan");
  await expect(plan.getByRole("listitem").filter({ hasText: "Smart Templates" })).toContainText("not available right now");
  await expect(plan.getByRole("listitem").filter({ hasText: "Posting to Facebook" })).toContainText("included");

  // Back on the plan: everything returns on the next load.
  for (const key of ["caption_templates", "scheduling", "video_uploads", "client_approval_links", "approval_workflow"]) setFeature(a.workspaceId, key, "plan");
  await open(page, `/posts/${postId}`);
  await expect(page.getByRole("button", { name: "Schedule post" })).toBeVisible();
  await openMenu();
  await expect(templatesLink.first()).toBeVisible();
  expect(errors, "script errors").toEqual([]);
});
