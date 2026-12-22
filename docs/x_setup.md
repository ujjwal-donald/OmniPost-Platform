# Connect X (Twitter)

**Every real post costs money.** X's listed prices on 22 December 2026: $0.015 for a post, **$0.20 for a post with a link**,
$0.010 each time an account is connected (reading its name), and $0.005 for a photo's alt text. Prices can change; the
current ones are in X's console. Set a **spending limit** there first.

## 1. Create the X app (once)

1. Open <https://console.x.com>, sign in, and create an app. X asks what it is for; answer truthfully, because X holds you to it.
2. Add credits and set a spending limit.
3. In the app's **user authentication settings**:
   - permissions: **Read and write**
   - type of app: **Web App** (a confidential client)
   - callback URL on this PC: `http://127.0.0.1:8000/api/v1/social/callback/x` (X wants `127.0.0.1`, not `localhost`)
   - callback URL on the live server: `https://<your domain>/api/v1/social/callback/x`
4. Copy the **OAuth 2.0 Client ID** and **Client Secret** (not the "API key").

## 2. Put the keys in the app

In `backend/.env` (on the live server, `deploy/.env`), add these lines and save:

```
X_CLIENT_ID=...
X_CLIENT_SECRET=...
```

Never put the secret in chat, email or git. Then run `scripts\docker-up.ps1` again.

## 3. Connect

**Social accounts → Connect X → Authorize app.** X then appears as a channel in Post Studio. The login renews itself before
each post; you only sign in again if X cancels it.

## What works

- Text up to 280 characters, counted X's way: any link is 23, an emoji is 2.
- Photos: JPG, PNG or WEBP. No GIFs or videos yet. X's documents say up to 20 photos in a post; our app allows 10 files.
- Most captions are too long for X. Tap the **X** channel and give it its own shorter text.
- X Premium accounts can write longer posts, but our app keeps to 280.

## X's rules to know

- The same post may not go to more than one X account. The app refuses it.
- X describes pay-per-use as being for small or early use with a limited number of users. A larger service needs their
  Enterprise plan. Check this with X before selling X posting to customers.
- The privacy policy and terms on our website do not mention X yet. Add it before customers use it.

## If something goes wrong

| Message | Fix |
|---|---|
| "X isn't set up on this server yet" | The two keys are empty, or the app was not restarted. |
| X shows "Something went wrong" | The callback URL in step 1.3 must be exactly the same. |
| "The X app is missing a product or permission" | Set permissions to Read and write, then connect again. |
| "no credits left" | Add credits at console.x.com, then try the post again. |
