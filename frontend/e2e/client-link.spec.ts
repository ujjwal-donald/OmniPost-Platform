/** Client links are for owners and managers: a team member could otherwise approve their own post with one. */
import { expect, test } from "@playwright/test";

import { newAccount, newBrandAndPost, open, signIn, watchErrors } from "./helpers";

test("a member sends to a manager; only the manager can share with the client", async ({ page, request, browser, baseURL }) => {
  const errors = watchErrors(page);
  const owner = await newAccount(request, "Olivia Owner");
  const member = await newAccount(request, "Wanda Writer");
  const headers = { Authorization: `Bearer ${owner.token}` };
  const added = await request.post(`/api/v1/workspaces/${owner.workspaceId}/members`, { headers, data: { email: member.email, role: "member" } });
  expect(added.ok(), await added.text()).toBe(true);
  const { brandId, postId } = await newBrandAndPost(request, { ...member, workspaceId: owner.workspaceId });
  const saved = await request.post(`/api/v1/brands/${brandId}/contacts`, { headers, data: { name: "Ramesh Patel", phone: "+919876543210" } });
  expect(saved.status(), await saved.text()).toBe(201);

  // The member: the client isn't on offer, and the screen says what to do instead.
  await page.addInitScript((id) => localStorage.setItem("acc-workspace", id), owner.workspaceId);
  await signIn(page, member);
  await open(page, `/posts/${postId}`);
  await page.getByRole("button", { name: /^Send for approval/ }).first().click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("Only owners and managers can send a post to a client.")).toBeVisible();
  await expect(dialog.getByText("Ramesh Patel")).toHaveCount(0);
  await dialog.getByRole("radio", { name: /Olivia Owner/ }).click();
  await dialog.getByRole("button", { name: "Send to Olivia" }).click();
  await expect(page.getByRole("heading", { name: "Review", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Share with client" })).toHaveCount(0);

  // The owner shares it from the same page.
  const boss = await (await browser.newContext({ baseURL })).newPage();
  await signIn(boss, owner);
  await open(boss, `/posts/${postId}`);
  await boss.getByRole("button", { name: "Share with client" }).click();
  await boss.getByRole("combobox", { name: "Client" }).click();
  await boss.getByRole("option", { name: "Ramesh Patel" }).click();
  await boss.getByRole("button", { name: "Create link" }).click();
  await expect(boss.getByLabel("Approval link")).toHaveValue(/\/a#/);

  // The member sees that it was shared, without the buttons that belong to a manager.
  await page.reload();
  await expect(page.getByRole("heading", { name: "Client links" })).toBeVisible();
  await expect(page.getByRole("button", { name: /Revoke|Resend/ })).toHaveCount(0);
  expect(errors).toEqual([]);
});
