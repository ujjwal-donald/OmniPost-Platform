/** The Connect LinkedIn button, and what the page says when someone comes back from LinkedIn. */
import { expect, test } from "@playwright/test";

import { expectNoSideways, newAccount, open, signIn, watchErrors } from "./helpers";

test("connect LinkedIn: goes to LinkedIn, and explains how it ended", async ({ page, request }) => {
  const errors = watchErrors(page);
  const a = await newAccount(request);
  await signIn(page, a);
  await open(page, "/social-accounts");
  // Each page load swaps the sign-in cookie: leaving before that finishes signs you out.
  const connectButton = page.getByRole("button", { name: "Connect LinkedIn" });
  await expect(connectButton).toBeVisible();
  await expectNoSideways(page, "social accounts");

  for (const [query, message] of [
    ["connected=1", /Connected 1 account\./],
    ["connected=0&reason=denied", /LinkedIn connection was cancelled/],
    ["connected=0&reason=app_setup", /LinkedIn app is missing a product or permission/],
    ["connected=0&reason=exchange_failed", /couldn.t finish connecting LinkedIn/],
    ["connected=0&reason=plan_limit", /your plan doesn.t have room/],
  ] as const) {
    await page.goto(`/social-accounts?platform=linkedin&${query}`);
    await expect(page.getByText(message)).toBeVisible();
    await expect(page).toHaveURL(/social-accounts$/);
    await expect(connectButton).toBeVisible();
  }

  // LinkedIn itself is replaced by a stub page: the test never leaves this machine.
  await page.route("**/connect/linkedin", (r) => r.fulfill({ json: { authorization_url: "https://www.linkedin.com/oauth/v2/authorization?state=x" } }));
  await page.route("https://www.linkedin.com/**", (r) => r.fulfill({ contentType: "text/html", body: "<h1>LinkedIn stub</h1>" }));
  await connectButton.click();
  await expect(page.getByRole("heading", { name: "LinkedIn stub" })).toBeVisible();
  expect(errors).toEqual([]);
});
