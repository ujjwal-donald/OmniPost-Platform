/** The monthly brand report: agency logo, numbers, printing, and the plan switch. */
import { deflateSync, crc32 } from "node:zlib";

import { expect, test } from "@playwright/test";

import { newAccount, newBrandAndPost, open, setFeature, signIn, watchErrors } from "./helpers";

/** A plain 40x20 blue PNG. */
function png(): Buffer {
  const chunk = (type: string, data: Buffer) => {
    const body = Buffer.concat([Buffer.from(type), data]);
    const size = Buffer.alloc(4);
    size.writeUInt32BE(data.length);
    const crc = Buffer.alloc(4);
    crc.writeUInt32BE(crc32(body));
    return Buffer.concat([size, body, crc]);
  };
  const header = Buffer.from([0, 0, 0, 40, 0, 0, 0, 20, 8, 2, 0, 0, 0]);
  const row = Buffer.concat([Buffer.from([0]), Buffer.alloc(120, Buffer.from([40, 60, 200]))]);
  return Buffer.concat([
    Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    chunk("IHDR", header), chunk("IDAT", deflateSync(Buffer.concat(Array(20).fill(row)))), chunk("IEND", Buffer.alloc(0)),
  ]);
}

test("an owner adds a logo and opens the month's report", async ({ page, request, isMobile }) => {
  test.slow();
  const errors = watchErrors(page);
  const a = await newAccount(request, "Report Owner");
  const { postId } = await newBrandAndPost(request, a);
  const headers = { Authorization: `Bearer ${a.token}` };
  for (const step of ["submit", "approve"]) {
    expect((await request.post(`/api/v1/posts/${postId}/${step}`, { headers })).status()).toBe(200);
  }

  await signIn(page, a);
  await open(page, "/settings");
  await page.getByLabel("Choose your logo image").setInputFiles({ name: "logo.png", mimeType: "image/png", buffer: png() });
  await expect(page.getByRole("img", { name: "Your logo" })).toBeVisible();

  if (isMobile) await page.getByRole("button", { name: "More" }).click();
  await page.getByRole(isMobile ? "menuitem" : "link", { name: "Reports", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Monthly report" })).toBeVisible();

  // Last month by default: nothing happened then.
  await expect(page.getByText(/No posts were published in/)).toBeVisible();

  // This month has the approval, and says it isn't over.
  await page.getByLabel("Month").click();
  await page.getByRole("option").first().click();
  const sheet = page.getByRole("article");
  await expect(sheet.getByText("This month isn’t over", { exact: false })).toBeVisible();
  await expect(sheet.getByText(/1 approval \(0 by the client, 1 by the team\)/)).toBeVisible();
  await expect(sheet.getByText("Sunrise Bakery")).toBeVisible();
  await expect(sheet.locator("header img").first()).toBeVisible();

  // Print shows the sheet only.
  await page.emulateMedia({ media: "print" });
  await expect(sheet).toBeVisible();
  await expect(page.getByRole("heading", { name: "Monthly report" })).toBeHidden();
  await page.emulateMedia({ media: "screen" });

  // Not in the plan: gone from the menu, explained on the page.
  setFeature(a.workspaceId, "branded_reports", "off");
  await open(page, "/reports");
  await expect(page.getByText(/The monthly report isn.t available/)).toBeVisible();
  expect(errors).toEqual([]);
});
