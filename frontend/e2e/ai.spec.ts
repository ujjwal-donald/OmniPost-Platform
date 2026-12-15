/**
 * AI writing in Post Studio, with the practice writer (AI_PRACTICE_MODE in
 * the browser-test API: placeholder text, no key, no cost): write, rewrite
 * and hashtags go into the editor, and saving marks the post AI-assisted.
 */
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

import { newAccount, newBrandAndPost, open, setFeature, expectNoSideways, setGlobalFeature, signIn, watchErrors } from "./helpers";
import { STAFF } from "./paths";

// Two tests here flip the platform-wide AI switch: one at a time, so neither turns it off under the other.
test.describe.configure({ mode: "default" });

const AI = ["ai_captions", "max_ai_tokens_per_month"];

test("write, rewrite and hashtags go into the editor; the saved post is AI-assisted", async ({ page, request }) => {
  test.skip(test.info().project.name !== "chrome", "Turns AI on for the whole test platform: runs in chrome only.");
  const errors = watchErrors(page);
  const a = await newAccount(request, "Asha Writes");
  const { brandId } = await newBrandAndPost(request, a);
  for (const key of AI) {
    setGlobalFeature(key, "on");
    setFeature(a.workspaceId, key, "on");
  }
  try {
    await signIn(page, a);
    await open(page, `/posts/new?brand=${brandId}`);

    // Write: three options from a brief; the second goes into the caption.
    await page.getByRole("button", { name: "Write with AI" }).click();
    const write = page.getByRole("dialog", { name: "Write with AI" });
    await write.getByLabel("What’s the post about?").fill("Diwali offer on cakes, ends Sunday");
    await write.getByRole("button", { name: "Write three options" }).click();
    await expect(write.getByText("[Practice option 1] Diwali offer on cakes, ends Sunday")).toBeVisible();
    await expect(write.getByText(/sent to our AI provider/)).toBeVisible();
    const axe = await new AxeBuilder({ page }).include('[role="dialog"]').withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"]).analyze();
    expect(axe.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => v.id), "accessibility").toEqual([]);
    await write.getByRole("button", { name: "Use option 2" }).click();
    await expect(write).toHaveCount(0);
    await expect(page.locator("#caption")).toHaveValue("[Practice option 2] Diwali offer on cakes, ends Sunday");
    await expect(page.locator("#cta")).toHaveValue("Find out more");
    // The draft saves itself with the suggestion: the post is marked.
    await expect(page.getByText("AI-assisted", { exact: true })).toBeVisible();

    // Rewrite: shorter.
    await page.getByRole("button", { name: "Rewrite" }).click();
    await page.getByRole("menuitem", { name: "Shorter" }).click();
    const rewrite = page.getByRole("dialog", { name: /Rewrite: shorter/ });
    await rewrite.getByRole("button", { name: "Use option 1" }).click();
    await expect(page.locator("#caption")).toHaveValue(/^\[Practice rewrite 1\] /);

    // Hashtags: suggestions not on the post yet, all added.
    const count = page.getByText(/^\d+ of 30$/);
    const before = Number((await count.textContent())!.split(" ")[0]);
    await page.getByRole("button", { name: "Suggest hashtags" }).click();
    const tags = page.getByRole("dialog", { name: "Suggest hashtags" });
    await tags.getByRole("button", { name: "Select all" }).click();
    await tags.getByRole("button", { name: /^Add \d+ hashtags?$/ }).click();
    await expect(tags).toHaveCount(0);
    await expect.poll(async () => Number((await count.textContent())!.split(" ")[0])).toBeGreaterThan(before);
    expect(errors, "script errors").toEqual([]);
  } finally {
    for (const key of AI) setGlobalFeature(key, "off");
  }
});

test("staff see a workspace's AI use in numbers, never its text", async ({ page, request }) => {
  test.skip(test.info().project.name !== "chrome", "Turns AI on for the whole test platform: runs in chrome only.");
  const errors = watchErrors(page);
  const name = `Ila Meter ${Date.now().toString(36)}`;
  const a = await newAccount(request, name);
  const { brandId } = await newBrandAndPost(request, a);
  for (const key of AI) {
    setGlobalFeature(key, "on");
    setFeature(a.workspaceId, key, "on");
  }
  try {
    for (const brief of ["Secret launch of plum cake", "Secret launch of rye bread"]) {
      const r = await request.post(`/api/v1/brands/${brandId}/ai/captions`, {
        headers: { Authorization: `Bearer ${a.token}` }, data: { brief, platforms: ["instagram"] },
      });
      expect(r.status(), await r.text()).toBe(200);
    }
    // A numbered allowance, so there is a share to show.
    const staff = await request.post("/api/v1/auth/login", { data: { email: STAFF.email, password: STAFF.password } });
    const limit = await request.put(`/api/v1/admin/workspaces/${a.workspaceId}/features/max_ai_tokens_per_month`, {
      headers: { Authorization: `Bearer ${(await staff.json()).access_token}` },
      data: { enabled: true, limit: 10_000, reason: "Browser test" },
    });
    expect(limit.status(), await limit.text()).toBe(200);
    await signIn(page, STAFF, /What needs a look/);
    await open(page, `/admin/workspaces/${a.workspaceId}/usage`);
    const panel = page.getByRole("region", { name: "AI writing this month" });
    const reading = (label: string) => panel.locator(".reading").filter({ hasText: label }).locator("dd").first();
    await expect(reading("Completed")).toHaveText("2");
    await expect(reading("Refused")).toHaveText("0");
    await expect(reading("Failed")).toHaveText("0");
    await expect(reading("Tokens used")).toHaveText(/^[1-9][\d,]*$/);
    const tokens = await reading("Tokens used").innerText();
    const share = `${Math.round(Number(tokens.replace(/,/g, "")) / 10) / 10}%`;
    await expect(panel.getByText(`of 10,000, ${share}`)).toBeVisible();
    await expect(page.getByText(/Secret launch/)).toHaveCount(0);
    await expect(panel.getByRole("button")).toHaveCount(0);   // staff only look
    await expectNoSideways(page, "workspace usage");

    // The report for every workspace shows the same figure.
    await open(page, "/admin/usage");
    await expect(page.getByRole("row").filter({ hasText: name })).toContainText(`${tokens} (${share})`);
    expect(errors, "script errors").toEqual([]);
  } finally {
    for (const key of AI) setGlobalFeature(key, "off");
  }
});

test("words to avoid: saved with a new brand, changed later, other guidelines kept", async ({ page, request }) => {
  const errors = watchErrors(page);
  const a = await newAccount(request, "Wanda Words");
  const headers = { Authorization: `Bearer ${a.token}` };
  const guidelines = async () => (await (await request.get(`/api/v1/workspaces/${a.workspaceId}/brands`, { headers })).json())[0];
  await signIn(page, a);
  await open(page, "/brands");

  await page.getByRole("button", { name: "Add a brand" }).click();
  const add = page.getByRole("dialog", { name: "Add a brand" });
  await add.getByLabel("Brand name").fill("Plum Bakery");
  await add.getByLabel("Words to avoid").fill("cheap, best in town\n Cheap ,, guaranteed");
  await add.getByRole("button", { name: "Add brand" }).click();
  await expect(add).toHaveCount(0);
  const brand = await guidelines();
  expect(brand.brand_guidelines).toEqual({ banned_terms: ["cheap", "best in town", "guaranteed"] });

  // Someone adds a palette while this page is open: saving the form must not lose it.
  const r = await request.patch(`/api/v1/brands/${brand.id}`, {
    headers, data: { brand_guidelines: { ...brand.brand_guidelines, palette: ["#123456"] } },
  });
  expect(r.status(), await r.text()).toBe(200);
  await page.getByRole("button", { name: "Edit", exact: true }).click();
  const edit = page.getByRole("dialog", { name: "Edit Plum Bakery" });
  const words = edit.getByLabel("Words to avoid");
  await expect(words).toHaveValue("cheap, best in town, guaranteed");

  // More than the AI writer reads is refused, in words.
  await words.fill(Array.from({ length: 51 }, (_, i) => `word${i}`).join(", "));
  await expect(edit.getByText("That’s 51 words or phrases. Keep it to 50.")).toBeVisible();
  await expect(edit.getByRole("button", { name: "Save" })).toBeDisabled();
  const axe = await new AxeBuilder({ page }).include('[role="dialog"]').withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"]).analyze();
  expect(axe.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => v.id), "accessibility").toEqual([]);

  await words.fill("cheap");
  await edit.getByRole("button", { name: "Save" }).click();
  await expect(edit).toHaveCount(0);
  expect((await guidelines()).brand_guidelines).toEqual({ banned_terms: ["cheap"], palette: ["#123456"] });
  await page.getByRole("button", { name: "Edit", exact: true }).click();
  await expect(words).toHaveValue("cheap");
  expect(errors, "script errors").toEqual([]);
});

test("without AI in the plan there are no AI buttons", async ({ page, request }) => {
  const a = await newAccount(request, "No AI");
  const { brandId } = await newBrandAndPost(request, a);
  setFeature(a.workspaceId, "ai_captions", "off");
  await signIn(page, a);
  await open(page, `/posts/new?brand=${brandId}`);
  await expect(page.getByRole("heading", { name: "Caption" }).first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Write with AI" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Suggest hashtags" })).toHaveCount(0);
});
