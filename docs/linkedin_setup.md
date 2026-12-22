# Connect LinkedIn

This connects a person's **own LinkedIn profile**. Company pages need LinkedIn's separate approval (see the end).

## 1. Create the LinkedIn app (once)

1. Open <https://www.linkedin.com/developers/apps> and sign in with your LinkedIn account.
2. Click **Create app**. Give it a name (without the word "LinkedIn"), a logo, and a LinkedIn company page. If you have no
   company page, create one first; it can be empty.
3. Open the **Products** tab and request both of these:
   - **Share on LinkedIn**
   - **Sign In with LinkedIn using OpenID Connect**
4. Open the **Auth** tab. Under **Authorized redirect URLs**, add exactly:
   - on this PC: `http://localhost:8000/api/v1/social/callback/linkedin`
   - on the live server: `https://<your domain>/api/v1/social/callback/linkedin`
5. On the same tab, copy the **Client ID** and the **Primary Client Secret**.

## 2. Put the keys in the app

In `backend/.env` (on the live server, `deploy/.env`), fill in these two lines and save:

```
LINKEDIN_CLIENT_ID=...
LINKEDIN_CLIENT_SECRET=...
```

Never put the secret in chat, email or git. Then run `scripts\docker-up.ps1` again.

## 3. Connect

**Social accounts → Connect LinkedIn → Allow.** The profile appears in the list. LinkedIn asks for a new sign-in about every
60 days; the app warns 7 days before.

## If something goes wrong

| Message | Fix |
|---|---|
| "LinkedIn isn't set up on this server yet" | The two keys are empty, or the app was not restarted. |
| LinkedIn says the redirect URI does not match | The redirect URL in step 1.4 must be exactly the same, letter for letter. |
| "The LinkedIn app is missing a product or permission" | Add both products in step 1.3, then connect again. |
| "We couldn't finish connecting LinkedIn" | Check the client secret, then connect again. |

## What works

Text, one photo, or 2–20 photos (JPG, PNG or GIF). No video yet.

## Company pages

These need LinkedIn's **Community Management API**: a registered business, a business email, a website with a privacy policy,
and a verified company page. LinkedIn reviews each request. Its guide asks for a **new, separate app** for this, so do not
add it to the app above. Our app does not have a page connection yet; it can be built once LinkedIn approves.
