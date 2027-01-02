/** Staff sign-in needs a code from a phone: setting it up, signing in with it, and a backup code. */
import { createHmac } from "node:crypto";

import { expect, test, type Page } from "@playwright/test";

import { expectNoSideways, makeStaff, newAccount, open, watchErrors } from "./helpers";

/** What an authenticator app shows (RFC 6238), `ahead` 30-second steps from now. */
function appCode(key: string, ahead = 0): string {
  const bits = [...key.replace(/\s/g, "")].map((c) => "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567".indexOf(c).toString(2).padStart(5, "0")).join("");
  const secret = Buffer.from(bits.match(/.{8}/g)!.map((b) => parseInt(b, 2)));
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30_000) + ahead));
  const digest = createHmac("sha1", secret).update(counter).digest();
  return String((digest.readUInt32BE(digest[19]! & 15) & 0x7fffffff) % 1_000_000).padStart(6, "0");
}

async function password(page: Page, who: { email: string; password: string }) {
  await page.getByLabel("Email").fill(who.email);
  await page.getByLabel("Password", { exact: true }).fill(who.password);
  await page.getByRole("button", { name: "Sign in" }).click();
}

/** The staff menu: always there on a wide screen, behind "Menu" on a phone. */
async function staffMenu(page: Page, isMobile: boolean) {
  if (isMobile) await page.getByRole("button", { name: "Menu", exact: true }).click();
  return page.locator("#admin-side");
}

async function signOut(page: Page, isMobile: boolean) {
  await (await staffMenu(page, isMobile)).getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByLabel("Email")).toBeVisible();
}

test("a new staff login sets up a phone, then needs a code every time", async ({ page, request, isMobile }) => {
  const errors = watchErrors(page);
  const me = await newAccount(request, "Nora Newstaff");
  makeStaff(me.email);
  const consoleHome = page.getByRole("heading", { name: /What needs a look/ }).first();

  // The password alone leads to the setup, not to the console.
  await open(page, "/admin");
  await password(page, me);
  await expect(page.getByRole("heading", { name: "Protect your staff login" })).toBeVisible();
  await page.getByLabel("Your password").fill(me.password);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByRole("img", { name: "QR code for your authenticator app" })).toBeVisible();
  await expectNoSideways(page, "second step setup");
  await page.getByText("Can’t scan it?").click();
  const key = (await page.locator("details p").textContent())!;
  await page.getByLabel("6-digit code").fill("000000");
  await page.getByRole("button", { name: "Turn on" }).click();
  await expect(page.getByRole("alert")).toContainText("That code isn't right");
  await page.getByLabel("6-digit code").fill(appCode(key));
  await page.getByRole("button", { name: "Turn on" }).click();

  // The backup codes are shown once: no going on before they are saved.
  const codes = page.getByRole("list", { name: "Backup codes" }).getByRole("listitem");
  await expect(codes).toHaveCount(10);
  const backup = (await codes.first().textContent())!;
  await expect(page.getByRole("button", { name: "Go to the staff console" })).toBeDisabled();
  await page.getByLabel("I have saved my backup codes").check();
  await page.getByRole("button", { name: "Go to the staff console" }).click();
  await expect(consoleHome).toBeVisible();
  await page.reload();
  await expect(consoleHome).toBeVisible(); // the session keeps it

  // Next time: the password, then a code. The next one, because each works once.
  await signOut(page, isMobile);
  await password(page, me);
  await expect(page.getByRole("heading", { name: "Enter your code" })).toBeVisible();
  await page.getByLabel("6-digit code").fill("123456");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("alert")).toContainText("That code isn't right");
  await page.getByLabel("6-digit code").fill(appCode(key, 1));
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(consoleHome).toBeVisible();

  // Without the phone: a backup code, and the profile says how many are left.
  await signOut(page, isMobile);
  await password(page, me);
  await page.getByLabel("6-digit code").fill(backup);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(consoleHome).toBeVisible();
  await (await staffMenu(page, isMobile)).getByRole("link", { name: "Your profile" }).click();
  await expect(page.getByText("9 backup codes left.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Use a new phone" })).toBeVisible();
  expect(errors).toEqual([]);
});
