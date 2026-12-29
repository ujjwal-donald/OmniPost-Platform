#!/bin/sh
# Encrypted backups of the production database (the `backup` service).
#
#   loop               every day: back up, copy to the second place, tidy up
#   now                one backup right away
#   list               the backups here and in the second place
#   check <file>       restore into a scratch database, show what is in it, drop it
#   replace <file>     make this backup the live database (the old one is kept beside it)
#
# Encrypted with age to BACKUP_PUBLIC_KEY. The private key is NOT on this
# server, so whoever steals the server or the second place can't read a backup.
# `check` and `replace` read it from standard input and never write it down.
# Database settings: PGHOST / PGUSER / PGPASSWORD / PGDATABASE. See deploy/README.md.
set -u
set -o pipefail
umask 077   # even encrypted: readable by their owner only

DIR=/backups
INTERVAL="${BACKUP_INTERVAL_SECONDS:-86400}"
KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"
KEEP_AT_LEAST=3      # whatever their age: when backups fail for weeks, the last good ones stay
LOOK_EVERY=900       # a failed backup or copy is tried again after 15 minutes
BUCKET="${BACKUP_S3_BUCKET:-}"
ERRORS=/tmp/backup-errors
mkdir -p "$DIR"

export RCLONE_CONFIG=/dev/null
export RCLONE_CONFIG_OFFSITE_TYPE=s3
export RCLONE_CONFIG_OFFSITE_PROVIDER=Other
export RCLONE_CONFIG_OFFSITE_ENDPOINT="${BACKUP_S3_ENDPOINT_URL:-}"
export RCLONE_CONFIG_OFFSITE_REGION="${BACKUP_S3_REGION:-auto}"
export RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID="${BACKUP_S3_ACCESS_KEY_ID:-}"
export RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY="${BACKUP_S3_SECRET_ACCESS_KEY:-}"
export RCLONE_S3_NO_CHECK_BUCKET=true   # the key may only touch objects, not create buckets

say() { echo "$(date -u +%FT%TZ) $*"; }
fail() { say "$*" >&2; exit 1; }
why() { grep -v '^age: warning' "$ERRORS" 2>/dev/null | tail -n 3 | tr '\n' ' ' | cut -c1-300; }
size_of() { stat -c %s "$1"; }

# ── What the staff console and its alerts read ─────────────────────────
note_run() {   # started, file, bytes, error
  psql -qX -v ON_ERROR_STOP=1 -v started="$1" -v file="$2" -v bytes="$3" -v error="$4" >/dev/null 2>&1 <<'SQL' \
    || say "note: could not write to backup_runs"
INSERT INTO backup_runs (started_at, file_name, size_bytes, error)
VALUES (to_timestamp(:'started'::bigint), NULLIF(:'file', ''), NULLIF(:'bytes', '')::bigint, NULLIF(:'error', ''));
DELETE FROM backup_runs WHERE finished_at < now() - interval '90 days';
SQL
}
note_copied() {   # file, bytes
  psql -qX -v ON_ERROR_STOP=1 -v file="$1" -v bytes="$2" >/dev/null 2>&1 <<'SQL' \
    || say "note: could not write to backup_runs"
WITH known AS (UPDATE backup_runs SET stored_offsite_at = now() WHERE file_name = :'file' RETURNING 1)
INSERT INTO backup_runs (started_at, file_name, size_bytes, stored_offsite_at)
SELECT now(), :'file', :'bytes'::bigint, now() WHERE NOT EXISTS (SELECT 1 FROM known);
SQL
}

# ── Making and copying ─────────────────────────────────────────────────
make_backup() {
  started=$(date +%s)
  name="omnipost-$(date -u +%Y%m%dT%H%M%SZ).dump.age"
  partial="$DIR/.partial"
  pipe=/tmp/backup-check; rm -f "$pipe" "$partial"; mkfifo "$pipe"
  : > "$ERRORS"
  # The dump is read back completely while it is being encrypted, so a broken
  # one is noticed now. It never touches the disk unencrypted.
  pg_restore -f /dev/null < "$pipe" 2>>"$ERRORS" & reader=$!
  pg_dump --format=custom 2>>"$ERRORS" | tee "$pipe" | age -r "$BACKUP_PUBLIC_KEY" -o "$partial" 2>>"$ERRORS"
  made=$?
  wait "$reader"; readable=$?
  rm -f "$pipe"
  if [ $made -eq 0 ] && [ $readable -eq 0 ] && [ -s "$partial" ]; then
    # Under its real name only now, so a half-finished one never looks like a backup.
    sync "$partial"; mv "$partial" "$DIR/$name"
    say "backup ok: $name ($(du -h "$DIR/$name" | cut -f1))"
    note_run "$started" "$name" "$(size_of "$DIR/$name")" ""
    return 0
  fi
  rm -f "$partial"
  say "BACKUP FAILED: $(why)" >&2
  note_run "$started" "" "" "backup failed: $(why)"
  return 1
}

copy_away() {   # everything not copied yet, so a day without network catches up
  [ -n "$BUCKET" ] || { say "WARNING: no second place is set (BACKUP_S3_BUCKET)" >&2; return 1; }
  result=0
  for file in "$DIR"/omnipost-*.dump.age; do
    [ -e "$file" ] || continue
    [ -e "$file.copied" ] && continue
    name=$(basename "$file"); : > "$ERRORS"
    if rclone copyto --retries 3 "$file" "offsite:$BUCKET/$name" 2>>"$ERRORS" \
       && there=$(rclone lsf --format s "offsite:$BUCKET/$name" 2>>"$ERRORS") && [ "$there" = "$(size_of "$file")" ]; then
      : > "$file.copied"
      say "copied to the second place: $name"
      note_copied "$name" "$there"
    else
      result=1
      say "COPY FAILED: $name: $(why)" >&2
      note_run "$(date +%s)" "" "" "copy to the second place failed: $(why)"
    fi
  done
  return $result
}

tidy() {
  # Names sort by time. The second place tidies itself with a rule on its side,
  # so the key kept on this server needs no right to delete there.
  ls -1 "$DIR"/omnipost-*.dump.age 2>/dev/null | sort -r | tail -n +$((KEEP_AT_LEAST + 1)) | while read -r file; do
    if [ -n "$(find "$file" -mtime +"$KEEP_DAYS")" ]; then rm -f "$file" "$file.copied"; fi
  done
}

due() { [ -z "$(find "$DIR" -name 'omnipost-*.dump.age' -mmin -$((INTERVAL / 60)))" ]; }

need_public_key() {
  echo test | age -r "${BACKUP_PUBLIC_KEY:-}" >/dev/null 2>&1 \
    || fail "BACKUP_PUBLIC_KEY is not a valid age key (it starts with age1). See deploy/README.md, Backups."
}
one_at_a_time() { exec 9>/tmp/backup.lock; flock 9; }

# ── Restoring ──────────────────────────────────────────────────────────
read_private_key() {
  if [ -t 0 ]; then
    printf 'Private key (AGE-SECRET-KEY-...), it is not shown: ' >&2
    stty -echo; read -r PRIVATE_KEY; stty echo; echo >&2
  else
    PRIVATE_KEY=$(cat)
  fi
  case "$PRIVATE_KEY" in *AGE-SECRET-KEY-*) ;; *) fail "That is not a private key. It starts with AGE-SECRET-KEY-." ;; esac
}
decrypt() {
  age -d -i /dev/fd/3 "$1" 3<<KEY
$PRIVATE_KEY
KEY
}
sql() { psql -qXAt -v ON_ERROR_STOP=1 -d "$1" -c "$2"; }

find_backup() {   # sets $file; fetched from the second place when it isn't here
  case "$1" in omnipost-*.dump.age) ;; *) fail "Name a backup. These exist:
$(list)" ;; esac
  case "$1" in */*) fail "Only the file name, please." ;; esac
  file="$DIR/$1"
  [ -e "$file" ] && return
  [ -n "$BUCKET" ] || fail "$1 is not here, and no second place is set."
  say "fetching $1 from the second place"
  rclone copyto "offsite:$BUCKET/$1" "$DIR/.fetched" && [ -s "$DIR/.fetched" ] || fail "$1 could not be fetched."
  mv "$DIR/.fetched" "$file"; : > "$file.copied"
}

restore_into() {   # database name, file: all of it, or nothing
  say "checking the whole file"
  decrypt "$2" > /dev/null || fail "This backup can't be opened: wrong private key, or a damaged file."
  sql postgres "DROP DATABASE IF EXISTS $1 WITH (FORCE)" 2>/dev/null
  # Owner and logins as in postgres-init/01-roles.sh; the rest is in the backup.
  sql postgres "CREATE DATABASE $1 OWNER omnipost_owner TEMPLATE template0" || fail "Could not create the database $1."
  sql postgres "REVOKE ALL ON DATABASE $1 FROM PUBLIC; GRANT CONNECT ON DATABASE $1 TO omnipost_app, omnipost_admin"
  say "restoring"
  if ! decrypt "$2" | pg_restore --exit-on-error --single-transaction -d "$1"; then
    sql postgres "DROP DATABASE IF EXISTS $1 WITH (FORCE)"
    fail "The restore failed. The live database was not touched."
  fi
  sql "$1" "ANALYZE"
}
contents() {
  sql "$1" "SELECT 'workspaces ' || (SELECT count(*) FROM workspaces) || ', logins ' || (SELECT count(*) FROM users)
    || ', posts ' || (SELECT count(*) FROM posts) || ', newest post ' || coalesce((SELECT max(created_at)::text FROM posts), 'none')
    || ', version ' || (SELECT version_num FROM alembic_version)"
}

make_safe() {   # what must not simply go on from where the backup was
  # Posts due since the backup may have gone out already. Sending them again
  # would post twice, so they become "started, no answer": within an hour the
  # app marks them "Check on the platform" and tells the team (tasks/cleanup.py).
  # Sessions ended since then (a stolen phone, somebody who left) must not
  # come back to life: everybody signs in again.
  psql -qXAt -v ON_ERROR_STOP=1 --single-transaction -d "$1" <<'SQL'
UPDATE posts SET status = 'publishing' WHERE status = 'scheduled'
   AND id IN (SELECT post_id FROM publish_jobs WHERE status = 'queued' AND scheduled_for <= now());
WITH due AS (UPDATE publish_jobs SET status = 'processing', started_at = now() - interval '2 hours'
             WHERE status = 'queued' AND scheduled_for <= now() RETURNING 1)
SELECT count(*) FROM due;
UPDATE refresh_tokens SET is_revoked = true WHERE NOT is_revoked;
SQL
}

list() {
  echo "Here:"; ls -1 "$DIR" | grep '^omnipost-.*\.dump\.age$' | sort -r | sed 's/^/  /'
  [ -n "$BUCKET" ] || { echo "Second place: not set"; return; }
  echo "Second place:"; rclone lsf --include 'omnipost-*.dump.age' "offsite:$BUCKET" | sort -r | sed 's/^/  /'
}

case "${1:-loop}" in
  loop)
    need_public_key
    while true; do
      ( one_at_a_time
        if due; then make_backup; fi
        copy_away; tidy )
      sleep "$LOOK_EVERY"
    done ;;
  now)
    need_public_key; one_at_a_time
    make_backup || exit 1
    copy_away; copied=$?; tidy; exit $copied ;;
  list) list ;;
  check)
    find_backup "${2:-}"; read_private_key; one_at_a_time
    restore_into restore_check "$file"
    say "this backup works. It holds: $(contents restore_check)"
    sql postgres "DROP DATABASE restore_check WITH (FORCE)" ;;
  replace)
    find_backup "${2:-}"; read_private_key; one_at_a_time
    in_use() { [ "$(sql postgres "SELECT count(*) FROM pg_stat_activity WHERE datname = '$PGDATABASE'")" != 0 ]; }
    in_use && fail "The database is in use. Stop the app first: docker compose -f docker-compose.prod.yml stop api worker beat"
    restore_into restore_new "$file"
    say "it holds: $(contents restore_new)"
    held=$(make_safe restore_new) || fail "The posts that were due could not be held back. The live database was not touched."
    in_use && fail "The app was started again meanwhile. Nothing was changed. Stop it and try once more."
    old="${PGDATABASE}_before_$(date -u +%Y%m%d%H%M%S)"
    psql -qX -v ON_ERROR_STOP=1 -d postgres <<SQL || fail "The databases could not be swapped. Nothing was changed."
BEGIN;
ALTER DATABASE $PGDATABASE RENAME TO $old;
ALTER DATABASE restore_new RENAME TO $PGDATABASE;
COMMIT;
SQL
    say "done: this backup is the live database now."
    say "posts held back because they may have gone out already: $held"
    say "Start the app:   docker compose -f docker-compose.prod.yml up -d"
    say "The database from before is kept as $old. When all is well, remove it:"
    say "  docker compose -f docker-compose.prod.yml exec postgres dropdb -U postgres $old" ;;
  *) exec "$@" ;;
esac
