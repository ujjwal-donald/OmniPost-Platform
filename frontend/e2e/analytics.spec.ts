/**
 * Performance numbers in the browser: on the post, on the Analytics page and in
 * the monthly report, and nothing at all while the feature is not released.
 */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext } from "@playwright/test";

import { expectNoSideways, newAccount, newBrandAndPost, open, runMetrics, setGlobalFeature, signIn, watchErrors, type Account } from "./helpers";

test.describe.configure({ mode: "serial" });
test.afterAll(() => setGlobalFeature("post_analytics", "off"));   // as customers have it today

async function publishTo(request: APIRequestContext, a: Account, postId: string, platforms: string[]) {
  const headers = { Authorization: `Bearer ${a.token}` };
  const ids: string[] = [];
  for (const platform of platforms) {
    const r = await request.post(`/api/v1/social/workspaces/${a.workspaceId}/connect/mock`, {
      headers, data: { platform, account_name: `${platform} page`, platform_account_id: `mock-${platform}-${Date.now().toString(36)}` },
    });
    expect(r.status(), await r.text()).toBe(201);
    ids.push((await r.json()).id);
  }
  for (const step of ["submit", "approve"]) expect((await request.post(`/api/v1/posts/${postId}/${step}`, { headers })).status()).toBe(200);
  const r = await request.post(`/api/v1/posts/${postId}/publish-now`, { headers, data: { social_account_ids: ids } });
  expect(r.status(), await r.text()).toBe(200);
}

test("numbers on the post, the Analytics page and the report", async ({ page, request, isMobile }) => {
  test.slow();
  const errors = watchErrors(page);
  setGlobalFeature("post_analytics", "on");
  const a = await newAccount(request, "Number Reader");
  const { postId } = await newBrandAndPost(request, a);
  await publishTo(request, a, postId, ["facebook", "linkedin"]);
  runMetrics(postId, 26);

  await signIn(page, a);
  await open(page, `/posts/${postId}`);
  const tile = page.getByRole("region", { name: "Performance" });
  await expect(tile.getByText("Views")).toBeVisible();
  await expect(tile.getByText("Numbers from LinkedIn aren’t available yet.")).toBeVisible();

  if (isMobile) await page.getByRole("button", { name: "More" }).click();
  await page.getByRole(isMobile ? "menuitem" : "link", { name: "Analytics", exact: true }).click();
  await expect(page.getByRole("heading", { name: /^Analytics/ })).toBeVisible();
  await expect(page.getByText("We have numbers for 1 of the 2 times a post was sent to an account.")).toBeVisible();
  await expect(page.getByText("None yet from LinkedIn.")).toBeVisible();
  const networks = page.getByRole("region", { name: "Views by network" });
  await expect(networks.getByRole("listitem").filter({ hasText: "LinkedIn" })).toContainText("–");   // not 0
  await expect(page.getByText("This needs at least 5 posts with numbers.")).toBeVisible();
  await expectNoSideways(page, "/analytics");
  const axe = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"]).analyze();
  expect(axe.violations.map((v) => v.id)).toEqual([]);

  await page.getByRole("button", { name: "7 days" }).click();
  await expect(page).toHaveURL(/days=7/);
  await expect(page.getByRole("region", { name: "Last 7 days" })).toBeVisible();
  await page.getByRole("region", { name: "Most viewed posts" }).getByRole("link").first().click();
  await expect(page).toHaveURL(new RegExp(postId));

  // The report of the month the post went out in: this one, or (just after the 1st) the last.
  const month = new Date(Date.now() - 26 * 3600_000).toLocaleDateString("en-CA").slice(0, 7);
  await open(page, `/reports?month=${month}`);
  const sheet = page.getByRole("article");
  await expect(sheet.getByRole("heading", { name: "Performance" })).toBeVisible();
  await expect(sheet.getByText("1 of 2 sends to a channel has numbers; the others are not counted.")).toBeVisible();
  expect(errors, "script errors").toEqual([]);
});

test("not released: no menu item, no numbers, and the page says so", async ({ page, request, isMobile }) => {
  setGlobalFeature("post_analytics", "off");
  const a = await newAccount(request, "Not Yet");
  await signIn(page, a);
  if (isMobile) await page.getByRole("button", { name: "More" }).click();
  await expect(page.getByRole(isMobile ? "menuitem" : "link", { name: "Reports", exact: true })).toBeVisible();
  await expect(page.getByRole(isMobile ? "menuitem" : "link", { name: "Analytics", exact: true })).toHaveCount(0);
  await open(page, "/analytics");
  await expect(page.getByText(/Analytics isn.t available/)).toBeVisible();
});
