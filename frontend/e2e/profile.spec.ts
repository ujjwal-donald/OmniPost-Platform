/**
 * Your profile: changing your own name and password, and what that means for
 * your other devices. Also for people the app has no workspace for: staff.
 */
import { expect, test } from "@playwright/test";

import { expectNoSideways, newAccount, open, signIn, watchErrors } from "./helpers";
import { STAFF } from "./paths";

const NEXT = "a-brand-new-password-1";

test("change your name and password; other devices are signed out", async ({ page, request, browser, baseURL }) => {
  const errors = watchErrors(page);
  const me = await newAccount(request, "Priya Sharma");
  await signIn(page, me);
  const phone = await (await browser.newContext({ baseURL })).newPage();
  await signIn(phone, me);

  await page.getByRole("button", { name: /account menu/i }).locator("visible=true").first().click();
  await page.getByRole("menuitem", { name: "Your profile" }).click();
  await expect(page.getByRole("heading", { name: "Your profile" })).toBeVisible();
  await expectNoSideways(page, "/profile");

  // The name, saved to the account and shown at once in the team list.
  await expect(page.getByRole("button", { name: "Save name" })).toBeDisabled();
  await page.getByLabel("Name", { exact: true }).fill("Priya Mehta");
  await page.getByRole("button", { name: "Save name" }).click();
  await expect(page.getByText("Name saved.")).toBeVisible();
  await expect(page.getByLabel("Email", { exact: true })).toHaveAttribute("readonly", "");
  await open(page, "/settings");
  await expect(page.locator("#team").getByText("Priya Mehta")).toBeVisible();

  // Mistakes are explained and change nothing.
  await open(page, "/profile");
  await expect(page.getByLabel("Name", { exact: true })).toHaveValue("Priya Mehta");
  const fill = async (current: string, next: string, again = next) => {
    await page.getByLabel("Current password").fill(current);
    await page.getByLabel("New password", { exact: true }).fill(next);
    await page.getByLabel("Type the new password again").fill(again);
    await page.getByRole("button", { name: "Change password" }).click();
  };
  const alert = page.getByRole("alert");
  await fill(me.password, NEXT, "something-else-1");
  await expect(alert).toContainText("The two new passwords are different");
  await fill(me.password, "short");
  await expect(alert).toContainText("at least 8 characters");
  await fill("not-my-password", NEXT);
  await expect(alert).toContainText("Your current password isn't right.");

  await fill(me.password, NEXT);
  await expect(page.getByText("Password changed. Your other devices were signed out.")).toBeVisible();
  await expect(page.getByLabel("Current password")).toHaveValue("");

  // This device goes on, also after a reload; the other one is out.
  await open(page, "/posts");
  await expect(page.getByRole("heading", { name: /^All Posts/ }).first()).toBeVisible();
  await open(phone, "/posts");
  await expect(phone.getByLabel("Email")).toBeVisible();
  await signIn(phone, { email: me.email, password: NEXT });
  // A 400 for the wrong password is expected in the console; nothing else is.
  expect(errors.filter((e) => !/400/.test(e)), "script errors").toEqual([]);
  await phone.context().close();
});

test("platform staff reach their profile from the console and go back", async ({ page }) => {
  await signIn(page, STAFF, /Overview|Workspaces|Logins|look/);
  await open(page, "/profile");
  await expect(page.getByRole("heading", { name: "Your profile" })).toBeVisible();
  await expect(page.getByLabel("Email", { exact: true })).toHaveValue(STAFF.email);
  await expectNoSideways(page, "/profile for staff");
  await page.getByRole("link", { name: "Back to the staff console" }).click();
  await expect(page).toHaveURL(/\/admin$/);
  await expect(page.locator("#admin-side").getByRole("link", { name: "Your profile" })).toHaveCount(1);
});
