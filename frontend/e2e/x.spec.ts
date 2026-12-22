/** X in Post Studio: it appears once an account is connected, and counts characters X's way. */
import { readFileSync } from "node:fs";
import path from "node:path";

import { AxeBuilder } from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

import { xLength } from "../src/lib/xLength";
import { expectNoSideways, newAccount, newBrandAndPost, open, signIn, watchErrors } from "./helpers";
import { E2E_DIR } from "./paths";

test("the browser counts X characters exactly as the server does", () => {
  const cases = JSON.parse(readFileSync(path.join(E2E_DIR, "../../backend/tests/x_length_cases.json"), "utf8")) as [string, number][];
  expect(cases.length).toBeGreaterThan(15);
  for (const [text, length] of cases) expect(xLength(text), text).toBe(length);
});

test("X joins the channels once connected, with its own count and preview", async ({ page, request }) => {
  const errors = watchErrors(page);
  const a = await newAccount(request);
  const { postId } = await newBrandAndPost(request, a, "Fresh croissants 🥐 at https://example.com/a/very/long/address/for/a/link");
  await signIn(page, a);
  await open(page, `/posts/${postId}`);
  await expect(page.getByRole("tab", { name: "LinkedIn" })).toBeVisible();
  await expect(page.getByRole("tab", { name: "X", exact: true })).toHaveCount(0);

  const made = await request.post(`/api/v1/social/workspaces/${a.workspaceId}/connect/mock`, {
    headers: { Authorization: `Bearer ${a.token}` },
    data: { platform: "x", account_name: "@aura", platform_account_id: `mock-x-${Date.now().toString(36)}`, account_type: "page" },
  });
  expect(made.status(), await made.text()).toBe(201);
  await page.reload();
  await page.getByRole("tab", { name: "X", exact: true }).click();
  const preview = page.getByRole("article", { name: "X post preview" });
  await expect(preview).toContainText("Fresh croissants");
  await expect(page.getByText("/ 280")).toBeVisible();
  await expectNoSideways(page, "Post Studio with X");
  const axe = await new AxeBuilder({ page }).include('article[aria-label="X post preview"]').analyze();
  expect(axe.violations.map((v) => v.id)).toEqual([]);
  await preview.screenshot({ path: test.info().outputPath("x.png") });
  expect(errors).toEqual([]);
});
