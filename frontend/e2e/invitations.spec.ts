/**
 * Team invitations, end to end in the browser: the owner invites, the email's
 * link is followed on another device, and the person lands in the team.
 */
import { expect, test, type APIRequestContext, type Browser, type Page } from "@playwright/test";

import { confirmSlip, expectNoSideways, finishSlip, linkIn, newAccount, open, readEmail, signIn, watchErrors, type Account } from "./helpers";
import { STAFF } from "./paths";

let n = 0;
const newEmail = () => `invited-${Date.now().toString(36)}-${(n++).toString(36)}-${Math.random().toString(36).slice(2, 7)}@example.com`;

async function anotherDevice(browser: Browser, baseURL: string | undefined): Promise<Page> {
  return (await browser.newContext({ baseURL })).newPage();
}

/** The email names the configured site; use this one. */
function joinPath(email: string): string {
  const url = new URL(linkIn(readEmail(email, "team_invitation"), /https?:\/\/\S+\/join#\S+/));
  return url.pathname + url.hash;
}

async function nameWorkspace(request: APIRequestContext, a: Account, name: string) {
  const r = await request.patch(`/api/v1/workspaces/${a.workspaceId}`, { headers: { Authorization: `Bearer ${a.token}` }, data: { name } });
  expect(r.status(), await r.text()).toBe(200);
}

async function inviteByApi(request: APIRequestContext, a: Account, email: string, role = "member") {
  const r = await request.post(`/api/v1/workspaces/${a.workspaceId}/invitations`, { headers: { Authorization: `Bearer ${a.token}` }, data: { email, role } });
  expect(r.status(), await r.text()).toBe(202);
}

const team = (page: Page) => page.locator("#team");
const waiting = (page: Page) => page.getByRole("region", { name: "Invitations", exact: true });

/** The team opens. Playwright's Windows build of Safari's engine (not real
 * Safari) now and then drops a request before sending it ("rewinding of the
 * data stream failed"); the page then says so and the person presses again. */
async function expectJoined(page: Page, message: string | RegExp) {
  const joined = page.getByText(message);
  const offline = page.getByRole("alert").filter({ hasText: "Can’t reach the server" });
  await expect(joined.or(offline).first()).toBeVisible();
  if (await offline.isVisible()) await page.getByRole("button", { name: /join/i }).click();
  await expect(joined).toBeVisible();
}

test("owner invites a new person, who joins with no workspace of their own", async ({ page, request, browser, baseURL }) => {
  const errors = watchErrors(page);
  const owner = await newAccount(request, "Priya Sharma");
  const name = `Bright Studio ${Date.now().toString(36)}`;
  await nameWorkspace(request, owner, name);
  const email = newEmail();

  await signIn(page, owner);
  await open(page, "/settings");
  await expect(page.locator("#self-approval")).toBeChecked();
  await team(page).getByLabel("Invite someone by email").fill(email);
  await team(page).getByRole("button", { name: "Send invitation" }).click();
  await expect(page.getByText(`Invitation sent to ${email}.`)).toBeVisible();
  await expect(waiting(page).getByText(email)).toBeVisible();
  await expect(waiting(page).getByText(/Sending the email|Email sent/)).toBeVisible();
  await expectNoSideways(page, "Settings with an invitation");
  // The link is for the invited person's inbox only.
  expect(await page.content()).not.toContain("/join#");

  const person = await anotherDevice(browser, baseURL);
  const personErrors = watchErrors(person);
  await open(person, joinPath(email));
  await expect(person.getByRole("heading", { name: `Join ${name}` })).toBeVisible();
  await expect(person.getByText(/Priya Sharma invited/)).toBeVisible();
  await expectNoSideways(person, "Join page");
  await person.getByLabel("Your name").fill("Rahul Verma");
  await person.getByLabel("Choose a password").fill("short");
  await expect(person.getByRole("button", { name: "Join the team" })).toBeDisabled();   // terms not agreed yet
  await person.getByLabel(/I agree to the Terms of Service/).check();
  await person.getByRole("button", { name: "Join the team" }).click();
  await expect(person.getByRole("alert")).toContainText("at least 8 characters");
  await person.getByLabel("Choose a password").fill("rahuls-password-1");
  // From the moment they join, the page must not offer "Join the team" again.
  await person.evaluate(() => {
    const w = window as unknown as { offeredAgain?: boolean };
    new MutationObserver(() => {
      // The form (with its password box) is gone, but a Join button is on the screen.
      if (document.querySelector("#password")) return;
      if (Array.from(document.querySelectorAll("button")).some((b) => /^Join/.test(b.textContent ?? ""))) w.offeredAgain = true;
    }).observe(document.body, { childList: true, subtree: true, characterData: true });
  });
  await person.getByRole("button", { name: "Join the team" }).click();
  await expectJoined(person, `You joined ${name}.`);
  await expect(person.getByRole("heading", { name: /Your Studio/ }).first()).toBeVisible();
  expect(new URL(person.url()).hash).toBe("");
  expect(await person.evaluate(() => (window as unknown as { offeredAgain?: boolean }).offeredAgain ?? false), "Join was offered again").toBe(false);

  // Exactly one workspace, in this session and after a reload.
  await person.reload();
  await expect(person.getByRole("heading", { name: /Your Studio/ }).first()).toBeVisible();
  await expect(person.getByRole("button", { name: /Switch workspace/ })).toHaveCount(0);

  // The owner sees them, the two-person rule switched on, and the bell says why.
  await open(page, "/settings");
  await expect(team(page).getByText("Rahul Verma")).toBeVisible();
  await expect(waiting(page)).toHaveCount(0);
  await expect(page.locator("#self-approval")).not.toBeChecked();
  await page.getByRole("button", { name: /^Notifications, \d+ unread/ }).locator("visible=true").first().click();
  await page.getByRole("menuitem").filter({ hasText: "Rahul Verma accepted the invitation" }).click();
  await expect(page).toHaveURL(/\/settings#team$/);

  // The link is spent.
  await open(person, "/");
  const again = await anotherDevice(browser, baseURL);
  await open(again, joinPath(email));
  await expect(again.getByRole("heading", { name: "You’re already in" })).toBeVisible();
  await signIn(again, { email, password: "rahuls-password-1" });
  expect(errors.concat(personErrors), "script errors").toEqual([]);
  await person.context().close();
  await again.context().close();
});

test("someone with a login signs in on the invitation and lands in the new team", async ({ page, request }) => {
  const errors = watchErrors(page);
  const owner = await newAccount(request, "Priya Sharma");
  const anita = await newAccount(request, "Anita Rao");
  const name = `Team ${Date.now().toString(36)}`;
  await nameWorkspace(request, owner, name);
  await inviteByApi(request, owner, anita.email, "admin");

  await open(page, joinPath(anita.email));
  await expect(page.getByText("You already have a login.")).toBeVisible();
  await page.getByLabel("Password", { exact: true }).fill("not-her-password");
  await page.getByRole("button", { name: "Sign in and join" }).click();
  await expect(page.getByRole("alert")).toContainText("Incorrect email or password");
  await page.getByLabel("Password", { exact: true }).fill(anita.password);
  await page.getByRole("button", { name: "Sign in and join" }).click();
  await expectJoined(page, `You joined ${name}.`);
  await expect(page.getByRole("heading", { name: /Your Studio/ }).first()).toBeVisible();
  // In the team she joined, not in her own workspace; both are in the menu.
  const ws = page.getByRole("button", { name: new RegExp(`${name}.*Switch workspace`) }).locator("visible=true").first();
  await expect(ws).toBeVisible();
  await ws.click();
  await expect(page.getByRole("menuitemradio")).toHaveCount(2);
  expect(errors, "script errors").toEqual([]);
});

test("already signed in: one button. Signed in as somebody else: not without signing out", async ({ page, request }) => {
  const errors = watchErrors(page);
  const owner = await newAccount(request, "Priya Sharma");
  const anita = await newAccount(request, "Anita Rao");
  const other = await newAccount(request, "Omar Other");
  await inviteByApi(request, owner, anita.email);

  await signIn(page, other);
  await open(page, joinPath(anita.email));
  await expect(page.getByText(`You’re signed in as ${other.email}.`)).toBeVisible();
  await expect(page.getByRole("button", { name: /^Join/ })).toHaveCount(0);
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("button", { name: "Sign in and join" })).toBeVisible();

  await signIn(page, anita);
  await open(page, joinPath(anita.email));
  await page.getByRole("button", { name: "Join the team" }).click();
  await expectJoined(page, /^You joined/);
  expect(errors, "script errors").toEqual([]);
});

for (const lost of ["request", "answer"] as const) {
  test(`connection lost while joining (the ${lost} never arrives): pressing again lands in the right team`, async ({ page, request }) => {
    const owner = await newAccount(request, "Priya Sharma");
    const name = `Team ${Date.now().toString(36)}`;
    await nameWorkspace(request, owner, name);
    // Joins with two newer workspaces of their own, so "the newest" would be wrong.
    const anita = await newAccount(request, "Anita Rao");
    await request.post("/api/v1/workspaces", { headers: { Authorization: `Bearer ${anita.token}` }, data: { name: "Her second one" } });
    await inviteByApi(request, owner, anita.email);
    let first = true;
    await page.route("**/api/v1/invitations/accept", async (route) => {
      if (!first) return route.continue();
      first = false;
      if (lost === "answer") {
        // Delivered for real, as the signed-in person; only the answer is lost.
        const r = await request.post("/api/v1/invitations/accept", {
          headers: { Authorization: (await route.request().allHeaders())["authorization"]! },
          data: route.request().postDataJSON(),
        });
        expect(r.status(), await r.text()).toBe(200);
      }
      await route.abort("connectionfailed");
    });
    await open(page, joinPath(anita.email));
    await page.getByLabel("Password", { exact: true }).fill(anita.password);
    await page.getByRole("button", { name: "Sign in and join" }).click();
    await expect(page.getByRole("alert").filter({ hasText: "Can’t reach the server" })).toBeVisible();
    await page.getByRole("button", { name: "Join the team" }).click();
    await expectJoined(page, `You joined ${name}.`);
    await expect(page.getByRole("button", { name: new RegExp(`${name}.*Switch workspace`) }).locator("visible=true").first()).toBeVisible();
  });
}

test("resend, cancel and decline", async ({ page, request, browser, baseURL }) => {
  const errors = watchErrors(page);
  const owner = await newAccount(request, "Priya Sharma");
  const email = newEmail();
  await inviteByApi(request, owner, email);
  const first = joinPath(email);

  await signIn(page, owner);
  await open(page, "/settings");
  await page.getByRole("button", { name: `Send the invitation to ${email} again` }).click();
  await expect(page.getByText(/A new invitation was sent/)).toBeVisible();
  const person = await anotherDevice(browser, baseURL);
  await open(person, first);
  await expect(person.getByRole("heading", { name: "This invitation doesn’t work" })).toBeVisible();

  // Declining needs a second tap, and opening the page did nothing.
  const second = joinPath(email);
  await open(person, "/login");
  await open(person, second);
  await person.getByRole("button", { name: "Decline the invitation" }).click();
  await person.getByRole("button", { name: "Decline", exact: true }).click();
  await expect(person.getByText("You declined the invitation.")).toBeVisible();
  await page.reload();
  await expect(waiting(page).getByText(/^Declined/)).toBeVisible();
  await page.getByRole("button", { name: `Remove ${email} from the list` }).click();
  await expect(waiting(page)).toHaveCount(0);

  // Cancelling asks first, then kills the link.
  const other = newEmail();
  await team(page).getByLabel("Invite someone by email").fill(other);
  await team(page).getByLabel("Role").click();
  await page.getByRole("option", { name: "Manager" }).click();
  await team(page).getByRole("button", { name: "Send invitation" }).click();
  await page.getByRole("button", { name: `Cancel the invitation to ${other}` }).click();
  await page.getByRole("button", { name: "Keep it" }).click();
  await expect(waiting(page).getByText(other)).toBeVisible();
  await page.getByRole("button", { name: `Cancel the invitation to ${other}` }).click();
  await page.getByRole("button", { name: "Cancel invitation" }).click();
  await expect(waiting(page)).toHaveCount(0);
  await open(person, joinPath(other));
  await expect(person.getByRole("heading", { name: "This invitation doesn’t work" })).toBeVisible();
  await open(person, "/join");
  await expect(person.getByRole("heading", { name: "This link is incomplete" })).toBeVisible();
  await person.context().close();
  expect(errors, "script errors").toEqual([]);
});

test("a manager may invite members only", async ({ page, request }) => {
  const owner = await newAccount(request, "Priya Sharma");
  const manager = await newAccount(request, "Anita Rao");
  await inviteByApi(request, owner, manager.email, "admin");
  const boss = newEmail();
  await inviteByApi(request, owner, boss, "admin");
  await open(page, joinPath(manager.email));
  await page.getByLabel("Password", { exact: true }).fill(manager.password);
  await page.getByRole("button", { name: "Sign in and join" }).click();
  await expectJoined(page, /^You joined/);
  await open(page, "/settings");
  await expect(team(page).getByText("only the owner can add a manager")).toBeVisible();
  await expect(team(page).getByText(boss)).toHaveCount(0);
  await team(page).getByLabel("Role").click();
  await expect(page.getByRole("option")).toHaveText(["Member"]);
});

test("removed from the only team: a clear page on every address, and a way on", async ({ page, request, browser, baseURL }) => {
  const errors = watchErrors(page);
  const owner = await newAccount(request, "Priya Sharma");
  const email = newEmail();
  await inviteByApi(request, owner, email);
  await open(page, joinPath(email));
  await page.getByLabel("Your name").fill("Rahul Verma");
  await page.getByLabel("Choose a password").fill("rahuls-password-1");
  await page.getByLabel(/I agree to the Terms of Service/).check();
  await page.getByRole("button", { name: "Join the team" }).click();
  await expectJoined(page, /^You joined/);

  const staff = await anotherDevice(browser, baseURL);
  await signIn(staff, STAFF, /Overview|Workspaces|Logins|look/);
  await open(staff, `/admin/workspaces/${owner.workspaceId}/members`);
  const row = staff.getByRole("row").filter({ hasText: email });
  await row.getByRole("button", { name: "Remove" }).click();
  await confirmSlip(staff, "Remove member");
  await finishSlip(staff);
  await staff.context().close();

  for (const path of ["/", "/posts", "/posts/new", "/calendar", "/templates", "/accounts", "/brands", "/settings"]) {
    await open(page, path);
    await expect(page.getByRole("heading", { name: "You’re not in a team yet" }), path).toBeVisible();
  }
  await expectNoSideways(page, "No-workspace page");
  await page.getByLabel("Or start your own workspace").fill("Rahul’s Shop");
  await page.getByRole("button", { name: "Create workspace" }).click();
  await expect(page.getByText("Workspace, team and usage")).toBeVisible();   // the screen they had asked for
  await expect(page.locator("#ws-name")).toHaveValue("Rahul’s Shop");
  expect(errors, "script errors").toEqual([]);
});

test("staff see waiting invitations, read-only", async ({ page, request }) => {
  const errors = watchErrors(page);
  const owner = await newAccount(request, "Priya Sharma");
  const email = newEmail();
  await inviteByApi(request, owner, email);
  await signIn(page, STAFF, /Overview|Workspaces|Logins|look/);
  await open(page, `/admin/workspaces/${owner.workspaceId}/members`);
  const row = page.getByRole("row").filter({ hasText: email });
  await expect(row).toBeVisible();
  await expect(row.getByRole("button")).toHaveCount(0);
  await open(page, "/admin/settings");
  await expect(page.getByText("allow_direct_member_add")).toBeVisible();
  expect(errors, "script errors").toEqual([]);
});

test("an invited person is told so on the sign-up page", async ({ page }) => {
  await open(page, "/register");
  await expect(page.getByText("Joining a team? Ask them to invite you")).toBeVisible();
});

test("the owner changes a role and removes a person; a manager can't", async ({ page, request, browser, baseURL }) => {
  const errors = watchErrors(page);
  const owner = await newAccount(request, "Priya Sharma");
  const anita = await newAccount(request, "Anita Rao");
  const name = `Team ${Date.now().toString(36)}`;
  await nameWorkspace(request, owner, name);
  await inviteByApi(request, owner, anita.email);
  const hers = await anotherDevice(browser, baseURL);
  await open(hers, joinPath(anita.email));
  await hers.getByLabel("Password", { exact: true }).fill(anita.password);
  await hers.getByRole("button", { name: "Sign in and join" }).click();
  await expectJoined(hers, `You joined ${name}.`);

  await signIn(page, owner);
  await open(page, "/settings");
  const row = team(page).getByRole("listitem").filter({ hasText: anita.email });
  const mine = team(page).getByRole("listitem").filter({ hasText: owner.email });
  await expect(row.getByText("Member", { exact: true })).toBeVisible();
  await expect(mine.getByRole("button")).toHaveCount(0);   // never on the owner's own row
  await expectNoSideways(page, "Team with actions");

  // Changed their mind: nothing happens.
  await row.getByRole("button", { name: "Make Anita Rao a manager" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Cancel" }).click();
  await expect(row.getByText("Member", { exact: true })).toBeVisible();

  await row.getByRole("button", { name: "Make Anita Rao a manager" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Make manager" }).click();
  await expect(page.getByText("Anita Rao is now a manager.")).toBeVisible();
  await expect(row.getByText("Manager", { exact: true })).toBeVisible();

  // She can invite now, but not change or remove anyone.
  await open(hers, "/settings");
  await expect(team(hers).getByLabel("Invite someone by email")).toBeVisible();
  await expect(team(hers).getByText("Only the owner can change someone’s role or remove them.")).toBeVisible();
  await expect(team(hers).getByRole("button", { name: /^(Make|Remove) / })).toHaveCount(0);

  await row.getByRole("button", { name: "Remove Anita Rao from the team" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Remove from team" }).click();
  await expect(page.getByText("Anita Rao was removed from the team.")).toBeVisible();
  await expect(row).toHaveCount(0);

  // She is out of this team, and still has her own workspace.
  await open(hers, "/settings");
  await expect(hers.getByRole("button", { name: /Switch workspace/ })).toHaveCount(0);
  await expect(team(hers).getByText(owner.email)).toHaveCount(0);
  expect(errors, "script errors").toEqual([]);
  await hers.context().close();
});
