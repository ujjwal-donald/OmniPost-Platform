# Deploying OmniPost to a server

This folder runs the whole product on **one Linux server with Docker**. Use it for the
owner's review environment and for the first real customers.
Your own computer keeps using `backend/docker-compose.yml`, which is unchanged.

| | Developer stack (`backend/`) | Production stack (`deploy/`) |
|---|---|---|
| Address | http://localhost:4173 | https://your-domain, with a certificate renewed automatically |
| Mode | development, demo data, API docs on | production, no demo data, no API docs |
| Database | `postgres` superuser, port open on your machine | no open port; three restricted logins (below) |
| Redis | no password | password required |
| API | 2 processes | 3 processes (`API_WORKERS`) |
| Photos | on disk | Cloudflare R2 / S3 (Meta downloads them by URL) |
| Backups | none | daily, encrypted, with a copy in a second place |
| Error alerts | none | Sentry, when `SENTRY_DSN` is set |

## 1. What you need

- A Linux server (VPS) with 2–4 CPUs, 4 GB RAM and Docker installed. Hetzner, DigitalOcean and
  Lightsail all work.
- One domain, with three **A records pointing at the server**: `example.com` (the public website,
  `SITE_DOMAIN`), `www.example.com` (sends visitors to `example.com`) and `app.example.com` (the app,
  `DOMAIN`). Ports 80 and 443 must be open. Caddy gets a certificate for each name.
- An R2 bucket (or S3) and an access key for it.
- Optional: a Sentry project (sentry.io, free tier) for error alerts.

## 2. First start

```sh
git clone <repo> omnipost && cd omnipost/deploy
cp .env.example .env
chmod 600 .env                 # only you may read it
nano .env                      # fill in EVERY value; .env.example says how to generate each
docker compose -f docker-compose.prod.yml up -d --build
```

The first start:

1. creates the database and its logins;
2. applies all migrations;
3. starts everything;
4. gets the HTTPS certificate.

Then:

1. Open `https://<SITE_DOMAIN>` (the website), press **Log in**, and register your own account on
   `https://<DOMAIN>`.
2. Make that account the first super admin. There is deliberately no web page for this:
   ```sh
   docker compose -f docker-compose.prod.yml exec api python -m app.cli grant-super-admin you@example.com
   ```
   The first time you open the staff console it asks you to set up the second step: a code from an
   authenticator app on your phone. Save the backup codes it shows. If a super admin loses both the
   phone and the codes, another one can reset it (Logins, open the person, **Reset second step**); if
   there is nobody else, do it here:
   ```sh
   docker compose -f docker-compose.prod.yml exec api python -m app.cli reset-second-step you@example.com
   ```
3. In the Meta developer console, set the OAuth redirect URI to
   `https://<DOMAIN>/api/v1/social/callback/facebook`, the Privacy Policy URL to
   `https://<SITE_DOMAIN>/privacy`, the Terms URL to `https://<SITE_DOMAIN>/terms` and the
   user data deletion callback to `https://<DOMAIN>/api/v1/webhooks/meta/data-deletion`.
4. In the admin console (Settings), set **contact_inbox_email** to the address that should receive
   messages from the website's contact form. Until then they are only stored.

**Keep a copy of `deploy/.env` somewhere safe, such as a password manager.**

- If you lose `FERNET_KEY`, every connected Facebook and Instagram account has to reconnect.
- If you lose `SECRET_KEY`, everyone is signed out.

## 3. Updating

```sh
cd omnipost && git pull
cd deploy && docker compose -f docker-compose.prod.yml up -d --build
```

New migrations run automatically before the API starts. The API is unavailable for a few seconds.

## 4. Database logins

These are created on the first start by `postgres-init/01-roles.sh`.

| Login | Used by | Can |
|---|---|---|
| `omnipost_owner` | migrations only | create and change tables (not a superuser) |
| `omnipost_app` | API, worker, scheduler | read and write rows. It cannot drop or alter tables, so a bug or an injection can't destroy the schema |
| `omnipost_admin_app` | the admin panel | read-only access to customer content. Passwords and tokens are unreadable (migration 0006) |
| `postgres` | backups, emergencies | everything |

**The init script runs only when the database volume is empty.** To change a password later:

```sh
docker compose -f docker-compose.prod.yml exec postgres psql -U postgres -c "ALTER ROLE omnipost_app PASSWORD '<new>'"
```

Then update `.env` and run `up -d`.

## 5. Backups

Every 24 hours the `backup` service:

1. makes a backup of the database and reads it back completely, so a broken one is noticed;
2. encrypts it. It never touches the disk unencrypted;
3. keeps it in `deploy/backups` for 14 days, and never deletes the newest three;
4. copies it to a second place.

If something fails it tries again every 15 minutes. After 30 hours without a fresh backup, or without
a fresh copy in the second place, the staff console raises an alert (and Sentry too, if it is set up).
The console's overview shows the last backup.

### Set it up (once)

**1. Make the keys, on your own computer and not on the server.** In the project folder:

```sh
docker build -t omnipost-backup deploy/backup
docker run --rm omnipost-backup age-keygen
```

It prints two keys:

- `AGE-SECRET-KEY-...` is the **private key**. It opens the backups. Save it in your password manager
  and in one more safe place, such as on paper. **Without it no backup can ever be opened, not by us
  either.** Never put it on the server.
- `age1...` is the **public key** (very long). It can only lock. Put it in `deploy/.env` as `BACKUP_PUBLIC_KEY`.

**2. Make the second place.** A private bucket at a company **other than** the one that runs the server
and the one that keeps the photos, for example Backblaze B2 if the photos are at Cloudflare R2.

- Make an access key for that bucket only, which may read, list and write, **but not delete**. Then
  somebody who breaks into the server can't delete the backups there.
- Add a rule to the bucket (a "lifecycle rule") that deletes files after **30 days**. Don't make it
  longer: our privacy page says deleted data leaves the backups within 30 days.
- Fill in the `BACKUP_S3_...` lines in `deploy/.env`.

**3. Start it and try it.**

```sh
docker compose -f docker-compose.prod.yml up -d --build backup
docker compose -f docker-compose.prod.yml logs backup          # "backup ok" and "copied to the second place"
docker compose -f docker-compose.prod.yml exec backup omnipost-backup list
```

**Two things are not in the backup:**

- `deploy/.env`. A restored database needs the same `FERNET_KEY` and `SECRET_KEY`: keep a copy of the
  file in your password manager.
- Photos and videos. They are in the object storage, which keeps its own copies, but a file deleted
  there is gone.

### Check that a backup works (before real customers, then every few months)

This restores a backup next to the live database, shows what is in it, and removes it again. The app
keeps running. It asks for the private key and doesn't write it down.

```sh
docker compose -f docker-compose.prod.yml exec backup omnipost-backup check omnipost-<time>.dump.age
```

### Go back to a backup

Everything after that backup is lost from the live database, so take a fresh one first if you can
(`exec backup omnipost-backup now`).

```sh
# 1. Stop everything that writes to the database
docker compose -f docker-compose.prod.yml stop api worker beat
# 2. Put the backup in place. The database from before is kept beside it.
docker compose -f docker-compose.prod.yml exec backup omnipost-backup replace omnipost-<time>.dump.age
# 3. Start again. This also applies newer migrations.
docker compose -f docker-compose.prod.yml up -d
```

If the restore fails, the live database is not touched.

What the restore takes care of:

- **No double posts.** A post that was due since the backup may have gone out already, so it isn't sent
  again. Within an hour the app marks it "Check on the platform" and tells the team, who can retry it.
- **Everybody signs in again**, so a session that was ended since the backup doesn't come back.

What you have to do yourself, for everything that happened after the backup was made:

- Look through the calendar. A post that was moved or cancelled since then has its old time again.
- Repeat data deletions: people or accounts erased since then are back in the database.
- Reset the passwords and staff roles that were changed because of a problem.

### The server is gone

1. Set up a new server as in sections 1 and 2, with **your saved copy of `deploy/.env`**, and start it.
2. `exec backup omnipost-backup list` shows the backups in the second place. Pick the right one by its
   time: the new server has already added one of its own, which is empty.
3. Go back to it as above. The file is fetched by itself.

The alternative is a managed database with point-in-time recovery (Neon, Supabase, RDS).
To use one, point the `DATABASE_URL`s at it, remove the `postgres` and `backup` services and set `BACKUP_ALERT_HOURS=0`.

## 6. Monitoring

- **Errors.** Set `SENTRY_DSN` (API and workers) and `VITE_SENTRY_DSN` (web app; it's built into
  the app, so rebuild after changing it).
  - Crashes, failed tasks and the publishing health check all arrive in Sentry.
  - No passwords, cookies, captions or other request bodies are sent.
- **Publishing health.** Every 5 minutes the scheduler checks for:
  - posts more than 10 minutes overdue (the scheduler or workers are down);
  - 5 or more failed posts in the last hour.

  Each problem is logged as an error, which Sentry turns into an alert.
- **Uptime.** Add a free external monitor (UptimeRobot, Better Stack) on
  `https://<DOMAIN>/api/v1/ready`. It returns 503 when the database or Redis is unreachable.
- **Logs.** `docker compose -f docker-compose.prod.yml logs -f api worker beat`. Each container keeps
  at most 5 × 20 MB of logs.

## 7. Trying it on your own computer

You can run the production stack locally with `DOMAIN=localhost` and different ports
(`HTTP_PORT=8080`, `HTTPS_PORT=8443`) as a separate project:

```sh
docker compose --env-file test.env -f docker-compose.prod.yml -p omnipost-prodtest up -d --build
```

Then open https://localhost:8443. The browser warns about the certificate, because Caddy uses its
own local certificate authority for `localhost`.
