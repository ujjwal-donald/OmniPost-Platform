/**
 * Client memory: what a client asked for is beside the caption the next time
 * someone writes for them. Nothing at all while the feature is not released.
 */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

import { expectNoSideways, newAccount, newBrandAndPost, open, setGlobalFeature, signIn, watchErrors, type Account } from "./helpers";

test.describe.configure({ mode: "serial" });
test.afterAll(() => setGlobalFeature("client_memory", "off")); // as customers have it today

/** The post goes to the client, who asks for changes on the no-login page. */
async function clientAsks(request: APIRequestContext, a: Account, brandId: string, postId: string, note: string) {
  const headers = { Authorization: `Bearer ${a.token}` };
  const contact = await request.post(`/api/v1/brands/${brandId}/contacts`, { headers, data: { name: "Ramesh Patel", phone: "+919876543210" } });
  expect(contact.status(), await contact.text()).toBe(201);
  const sent = await request.post(`/api/v1/posts/${postId}/submit`, { headers, data: { assign_to_contact_id: (await contact.json()).id } });
  expect(sent.status(), await sent.text()).toBe(200);
  const token = (await sent.json()).approval_link.url.split("#")[1];
  const said = await request.post("/api/v1/public/approval/decide", { data: { token, decision: "request_changes", name: "Ramesh Patel", note } });
  expect(said.status(), await said.text()).toBe(200);
}

async function expectAccessible(page: Page) {
  const axe = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"]).analyze();
  expect(axe.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(" ")}`)).toEqual([]);
}

test("a client's request becomes a rule, and is there for the next post", async ({ page, request, isMobile }) => {
  test.slow();
  const errors = watchErrors(page);
  setGlobalFeature("client_memory", "on");
  const a = await newAccount(request, "Memory Keeper");
  const { brandId, postId } = await newBrandAndPost(request, a, "Croissants for only 99 rupees");
  await clientAsks(request, a, brandId, postId, "Please remove the price <b>now</b>");
  await signIn(page, a);

  // The request itself: the client's name, and "Keep as a rule" right there.
  await open(page, `/posts/${postId}`);
  await expect(page.getByText("Ramesh Patel (client) asked for changes.")).toBeVisible();
  await page.getByRole("button", { name: "Keep as a rule" }).first().click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByLabel("Rule")).toHaveValue("Please remove the price <b>now</b>"); // plain text, never formatting
  await expectAccessible(page);
  await dialog.getByLabel("Rule").fill("Never show prices");
  await dialog.getByRole("button", { name: "Save rule" }).click();
  await expect(dialog).toHaveCount(0);

  // The next post for the same brand, before a word is written.
  await open(page, `/posts/new?brand=${brandId}`);
  const panel = page.getByRole("region", { name: "What this client asked for" });
  await expect(panel.getByText("1 rule, 1 comment")).toBeVisible();
  if (isMobile) {
    await expect(panel.getByText("Never show prices")).toHaveCount(0); // closed on a phone
    await panel.getByRole("button", { name: /What this client asked for/ }).click();
  }
  await expect(panel.getByText("Never show prices")).toBeVisible();
  await expect(panel.getByText("Kept as a rule")).toBeVisible();
  await panel.getByRole("button", { name: "What the post said" }).click();
  await expect(panel.getByText("Croissants for only 99 rupees")).toBeVisible();
  await expectNoSideways(page, "Post Studio with the client memory");
  await expectAccessible(page);

  await panel.getByRole("button", { name: "Add a rule" }).click();
  await dialog.getByLabel("Rule").fill("Festival posts in Hindi");
  await dialog.getByLabel("Who asked for it (optional)").fill("Neha");
  await dialog.getByRole("button", { name: "Save rule" }).click();
  await expect(panel.getByText("2 rules, 1 comment")).toBeVisible();
  expect(errors, "script errors").toEqual([]);

  // The whole memory on the Brands page: change, remove, search, hide.
  await open(page, "/brands");
  await page.getByRole("button", { name: "Client memory" }).click();
  await expectNoSideways(page, "Brands page with the client memory");
  await expectAccessible(page);
  await dialog.getByRole("button", { name: "Change the rule: Festival posts in Hindi" }).click();
  await dialog.getByLabel("Rule").fill("Festival posts in Marathi");
  await dialog.getByRole("button", { name: "Save rule" }).click();
  await expect(dialog.getByText("Festival posts in Marathi")).toBeVisible();
  await dialog.getByRole("button", { name: "Remove the rule: Festival posts in Marathi" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Remove rule" }).click();
  await expect(dialog.getByText("Festival posts in Marathi")).toHaveCount(0);
  await dialog.getByRole("searchbox", { name: "Search the comments" }).fill("logo");
  await expect(dialog.getByText("No comments match.")).toBeVisible();
  await dialog.getByRole("searchbox", { name: "Search the comments" }).fill("PRICE");
  await dialog.getByRole("button", { name: "Hide", exact: true }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Hide comment" }).click();
  await expect(dialog.getByText("When someone asks for changes to a post, it shows here.")).toBeVisible();
  await expect(dialog.getByText("Never show prices")).toBeVisible();
  expect(errors, "script errors").toEqual([]);
});

test("not released: nothing about it anywhere", async ({ page, request }) => {
  setGlobalFeature("client_memory", "off");
  const a = await newAccount(request, "Not Yet");
  const { brandId, postId } = await newBrandAndPost(request, a);
  await clientAsks(request, a, brandId, postId, "Bigger logo");
  await signIn(page, a);
  await open(page, `/posts/${postId}`);
  await expect(page.getByText("Ramesh Patel (client) asked for changes.")).toBeVisible();
  await expect(page.getByText("What this client asked for")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Keep as a rule" })).toHaveCount(0);
  await open(page, "/brands");
  await expect(page.getByRole("button", { name: "Client contacts" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Client memory" })).toHaveCount(0);
});
