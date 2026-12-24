/**
 * Automated accessibility check (axe-core, WCAG 2.2 A and AA rules) on the
 * main screens, in both themes, for customers and staff. Fails on serious or
 * critical problems; axe finds about a third of real issues, so this is a
 * floor, not a substitute for trying the app with a keyboard and a screen
 * reader.
 */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { newAccount, newBrandAndPost, open, signIn } from "./helpers";
import { STAFF } from "./paths";

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function problems(page: Page): Promise<string[]> {
  await page.waitForLoadState("networkidle");
  const result = await new AxeBuilder({ page }).withTags(TAGS).analyze();
  return result.violations
    .filter((v) => v.impact === "serious" || v.impact === "critical")
    .flatMap((v) => v.nodes.map((n) => `${v.id}: ${n.target.join(" ")} (${v.help})`));
}

test("public pages", async ({ page }) => {
  for (const path of ["/login", "/register", "/forgot-password"]) {
    await open(page, path);
    expect(await problems(page), path).toEqual([]);
  }
});

test("customer screens, dark and light", async ({ page, request }) => {
  test.slow();
  const a = await newAccount(request, "Axe Owner");
  const { brandId, postId } = await newBrandAndPost(request, a);
  const headers = { Authorization: `Bearer ${a.token}` };
  const account = await request.post(`/api/v1/social/workspaces/${a.workspaceId}/connect/mock`, {
    headers, data: { platform: "facebook", account_name: "Test page", platform_account_id: `mock-${Date.now().toString(36)}` },
  });
  expect(account.status(), await account.text()).toBe(201);
  await signIn(page, a);
  for (const theme of ["dark", "light"]) {
    expect((await request.patch("/api/v1/auth/me", { headers, data: { theme_preference: theme } })).status()).toBe(200);
    for (const path of ["/", "/posts", `/posts/${postId}`, `/posts/new?brand=${brandId}`, "/calendar", "/templates", "/accounts", "/brands", "/reports", "/settings", "/profile"]) {
      await open(page, path);
      expect(await problems(page), `${theme} ${path}`).toEqual([]);
    }
  }
});

test("staff console", async ({ page, request }) => {
  const a = await newAccount(request, "Axe Customer");
  await signIn(page, STAFF, /What needs a look|Workspaces|Logins/);
  for (const path of ["/admin", "/admin/alerts", "/admin/usage", "/admin/workspaces", `/admin/workspaces/${a.workspaceId}/usage`, "/admin/settings"]) {
    await open(page, path);
    expect(await problems(page), path).toEqual([]);
  }
});

test("tablet layout (icon rail)", async ({ page, request, isMobile }) => {
  test.skip(isMobile, "The rail only appears between phone and desktop widths.");
  await page.setViewportSize({ width: 820, height: 1180 });
  const a = await newAccount(request, "Axe Tablet");
  const { postId } = await newBrandAndPost(request, a);
  await signIn(page, a);
  for (const path of ["/", "/posts", `/posts/${postId}`, "/settings"]) {
    await open(page, path);
    expect(await problems(page), `tablet ${path}`).toEqual([]);
  }
});
