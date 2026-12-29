/** Opening the app asks the server once for the whole frame, and copes when that one request fails. */
import { expect, test, type Page } from "@playwright/test";

import { newAccount, newBrandAndPost, open, signIn, watchErrors } from "./helpers";

function watchRequests(page: Page) {
  const seen: string[] = [];
  page.on("request", (r) => {
    const { pathname } = new URL(r.url());
    if (pathname.startsWith("/api/v1/")) seen.push(pathname.slice("/api/v1".length).replace(/[0-9a-f-]{36}/g, "ID"));
  });
  return seen;
}

const FRAME = ["/workspaces", "/workspaces/ID/brands", "/workspaces/ID/members", "/workspaces/ID/features",
  "/workspaces/ID/notifications/unread-count", "/social/workspaces/ID/accounts"];

test("a page opens with one request for the menu, brands and bell", async ({ page, request }) => {
  const errors = watchErrors(page);
  const me = await newAccount(request);
  const { postId } = await newBrandAndPost(request, me);
  await signIn(page, me);
  await expect(page.getByText("Sunrise Bakery").first()).toBeVisible();

  const seen = watchRequests(page);
  await open(page, "/calendar");
  // Its own list: posts without a date, straight from the server.
  await expect(page.getByRole("link", { name: /Morning croissants/ })).toHaveAttribute("href", `/posts/${postId}`);
  await page.waitForLoadState("networkidle");
  expect(seen.filter((p) => p === "/start")).toHaveLength(1);
  expect(seen.filter((p) => FRAME.includes(p))).toEqual([]);
  expect(errors).toEqual([]);
});

test("if that request fails, the parts are asked for one by one", async ({ page, request }) => {
  const me = await newAccount(request);
  await newBrandAndPost(request, me);
  await page.route("**/api/v1/start*", (r) => r.fulfill({ status: 500, json: { detail: "broken" } }));
  await signIn(page, me);
  await expect(page.getByText("Sunrise Bakery").first()).toBeVisible();
  await expect(page.getByText("Couldn’t load")).toHaveCount(0);
});
