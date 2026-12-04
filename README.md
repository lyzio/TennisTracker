# TennisTracker

A small self-hosted tennis score tracker for a group of friends.
Flask + SQLite in one container. Website with a guide: https://lyzio.github.io/TennisTracker/ (source in `docs/`;
the screenshots come from `python tools/screenshots.py`, with invented data).

* Any number of players (singles).
* Personal login: nickname + 6-digit PIN, with an optional name shown to others. `/admin` (password) manages the players.
* Only the two players in a match, and the admin, can change it.
* Optional mail: PIN links, and game invitations with calendar file and accept/decline.
* Live scoring, point by point or just games (with an optional note of a game's score), with undo. Or type in the result.
* Planned games with date, time and place, an "Add to calendar" button, and a reminder mail the day before (with the calendar file).
* After a match: result mail to both players, and a choice of who books the next game (loser, winner, take turns or nobody),
  with an automatic "Don't forget to book the next tennis match" reminder after 3, 7 or 14 days.
* Date suggestions, like Doodle: suggest days (optionally "after 18:00"), the other player marks which work,
  and either one books the real time and place, which sends the invitation.
* Set point and match point notices while scoring; serve and break point statistics, win streaks, a progress chart and seasons.
* A daily backup of the database, and optionally an encrypted copy of it on another machine (SFTP, S3 or WebDAV).
* Notifications (Web Push) on phones and computers where the app is saved: results, reminders, invitations, date suggestions,
  the day before, and "time to get ready" a chosen time before a game (30 min to 3 h). Per player and per kind, set under Me.
  Needs `PUBLIC_URL` (HTTPS). On iPhone the site must be added to the Home Screen first. Turn off for everyone with `PUSH=0`.
* Rackets per player (with when they were strung), chosen per match, with statistics per racket.
* "I can't come" (cancels the game and suggests new days), saved places (a place typed in any case, with extra spaces or hyphens uses the saved spelling; a likely typo gets a "Did you mean ...?"; the admin can merge old spellings), court cost with a running balance, surface and match type.
* Links to recordings on each match.
* Head-to-head between any two players, a table and a who-beats-whom grid.
* Elo rating next to win % in the standings, "Year in review" (a player's year: matches, streak, most played opponent, win %
  per surface), and milestones after a match ("10th meeting", "first win over X in 7 matches", "longest match").
* On a finished match: up to 4 pictures (shrunk in the phone, location and camera data removed on the server, shown only to
  logged-in players), emoji reactions, short comments (200 characters, 30 per match), and badges (Bagel, Perfect match,
  Comeback, Marathon, Tie-break, Revenge, On fire). Your badge totals are under Me. "Player of the month" is at /month.
* Your year in tennis by mail on 28 December (a title such as "Streak Machine", best month, favourite weekday, most uneven
  rivalry, racket of the year, time on court). Each player can switch it off under Me; the admin can send it early from /admin.
* "Share the result as a picture" on a finished match: a square result card (drawn on the server with Pillow and the Inter
  font, see `app/fonts`) for a chat; the phone's share sheet opens where the browser supports it.
* "Who wants to play?": post a day you want to play, the others tap "I'm in" (push tells them), you pick who to play with
  and the game is planned with an invitation.
* Repeating games: "Repeat this game" on a match keeps the next 4 games planned (every week or every second week, same
  weekday, time, place and format) with an invitation for each. A cancelled game is skipped; pause or stop it under Me.
* Calendar subscription: under Me, a secret link adds your planned games to your phone's calendar (they move and disappear by
  themselves). A new link stops the old one.
* Playing time: matches scored point by point show how long they took and the longest game; the stats page lists the longest matches.
* A short rules summary with a link to the official Rules of Tennis.
* Can be saved as an app on the phone (needs HTTPS).

## Image

GitHub Actions runs the tests and publishes `ghcr.io/lyzio/tennistracker:latest` on every push to `master`.
A tag `vX.Y.Z` also gives a version tag. **x86-64 (linux/amd64) only.**

## Install (rootless Podman behind Caddy)

| Path | Purpose |
|---|---|
| `/home/lyzio/podman-files/tennis/` | `tennis-compose.yaml`, `tennis.env`, `tennis.caddy` |
| `/opt/container-data/tennis/data/` | `tennis.db` (+ `-wal`/`-shm`) and `secret.key` |
| `/opt/container-data/caddy/conf/tennis.caddy` | Caddy site, imported from the main Caddyfile |

```bash
# 1. storage
sudo mkdir -p /opt/container-data/tennis/data
sudo chown -R 1000:1000 /opt/container-data/tennis

# 2. files
mkdir -p /home/lyzio/podman-files/tennis && cd /home/lyzio/podman-files/tennis
base=https://raw.githubusercontent.com/lyzio/TennisTracker/master
for f in tennis-compose.yaml tennis.env.example tennis.caddy; do curl -fsSLO "$base/$f"; done

# 3. settings + start
[ -f tennis.env ] || cp tennis.env.example tennis.env
chmod 600 tennis.env
nano tennis.env                       # ADMIN_PASSWORD, and mail settings if wanted
podman-compose -f tennis-compose.yaml pull
podman-compose -f tennis-compose.yaml up -d
curl -s 127.0.0.1:8103/health         # ok

# 4. caddy: set your own hostname first
sed -i 's/tennis.example.com/tennis.YOURDOMAIN/' tennis.caddy
sudo cp tennis.caddy /opt/container-data/caddy/conf/
grep -qx 'import tennis.caddy' /opt/container-data/caddy/conf/Caddyfile ||
  echo 'import tennis.caddy' | sudo tee -a /opt/container-data/caddy/conf/Caddyfile
podman exec systemd-caddy caddy validate --config /etc/caddy/Caddyfile
podman exec systemd-caddy caddy reload --config /etc/caddy/Caddyfile
```

## Update

```bash
cd /home/lyzio/podman-files/tennis
podman-compose -f tennis-compose.yaml pull && podman-compose -f tennis-compose.yaml up -d
```

The database is upgraded automatically on start.

## First use

1. Open `https://<your site>/admin` (best on a computer) and log in with `ADMIN_PASSWORD`.
2. Add the players (or add e-mail addresses to existing ones).
3. For each: **Mail a PIN link**, **Show a PIN link** (send it yourself) or **Set PIN**.

Later, per player:

* **Unlock**: lifts the block after too many wrong PINs. The PIN stays the same.
* **Remove login**: the player is logged out and the calendar link, notification devices and mail links already sent stop
  working. Mails are still sent to the player, and the links in new mails work.

A date-suggestion link in a mail works up to and including the last suggested day.

### Forgotten admin password

On the server, while the app is running:

```bash
podman exec tennis python reset_admin.py
podman logs tennis 2>&1 | grep 'admin password'
```

A new random password is written to the log. Log in at `/admin` with it; you then have to choose your own
(at least 10 characters). All admin sessions end; players are not affected.

From then on the password is stored (hashed) in the database and `ADMIN_PASSWORD` in `tennis.env` is no longer used
to log in, but the line must stay (the app needs it to start). Restoring an older database also brings back the
admin password of that time; run the reset again. Too many wrong tries still lock the log in for 15 minutes.

### Extra lock on /admin with Authelia (optional)

If you run [Authelia](https://www.authelia.com/), it can ask for a second factor before `/admin` is shown. Examples for
Caddy, nginx and Traefik, and how to test it: [`authelia/`](authelia/README.md).

## Mail

| Key | Example |
|---|---|
| `PUBLIC_URL` | `https://tennis.example.com` (used in mailed links) |
| `SMTP_HOST` / `SMTP_PORT` | your relay, `587` (STARTTLS) or `465` (TLS) |
| `SMTP_USER` / `SMTP_PASS` | relay login |
| `MAIL_FROM` | `Tennis <tennis@example.com>` |

Mail is on when `PUBLIC_URL`, `SMTP_HOST` and `MAIL_FROM` are set. Use one `KEY=value` per line, without quotes.
Test it from `/admin`.

Brevo example (any SMTP provider works the same way):

```
PUBLIC_URL=https://tennis.example.com
SMTP_HOST=smtp-relay.brevo.com
SMTP_PORT=587
SMTP_USER=<SMTP login shown in Brevo>
SMTP_PASS=<Brevo SMTP key>
MAIL_FROM=Tennis <tennis@example.com>
```

## Backup off the server

The daily backup lives on the same machine as the app. To keep a copy somewhere else, set a target in `tennis.env`.
Off unless `BACKUP_TARGET` is set. One target at a time.

Each day the app makes **one encrypted file**, `tennis-YYYYMMDD.tar.gz.age`, holding the database, `vapid.pem` and `secret.key`,
and puts it on the target. The newest `BACKUP_REMOTE_KEEP` files are kept there (default 30); other files in the folder are left alone.
If a copy fails, it tries again every 15 minutes. `/admin` shows when the last copy worked, the last problem, and has a **Copy now** button.

| Key | Meaning |
|---|---|
| `BACKUP_TARGET` | `sftp`, `s3` or `webdav`. Empty = off |
| `BACKUP_PASSWORD` | encrypts every file. **Also keep it somewhere other than this server** (a password manager): without it the copies cannot be opened |
| `BACKUP_PHOTOS` | `1` also puts the match pictures in the encrypted off-site copy (they are read into memory while packing, so keep the total modest). Default: pictures are not copied. |
| `BACKUP_REMOTE_KEEP` | number of daily copies to keep on the target (default 30) |

Only the lines for your target are needed:

| Target | Keys |
|---|---|
| SFTP (your own server) | `SFTP_HOST` (`host` or `host:port`), `SFTP_USER`, `SFTP_PATH` (folder, made if missing), and `SFTP_KEY` (a private key file, e.g. `/data/backup_key`; `SFTP_PASS` then is its passphrase, if any) **or** `SFTP_PASS` (login password). The server's host key is remembered on first contact in `data/known_hosts`; if it changes later, the copy stops with a message (delete the file if the server was reinstalled). |
| S3 (Backblaze B2, Wasabi, MinIO, AWS …) | `S3_ENDPOINT` (e.g. `https://s3.eu-central-003.backblazeb2.com`), `S3_BUCKET`, `S3_KEY_ID`, `S3_KEY`, and optionally `S3_PATH` (folder in the bucket) |
| WebDAV (Nextcloud …) | `WEBDAV_URL` (the folder, which must exist; `https://` only), `WEBDAV_USER`, `WEBDAV_PASS` |

An example for Backblaze B2 is in `tennis.env.example`. After editing `tennis.env`: `podman-compose -f tennis-compose.yaml up -d --force-recreate`.

### Restore from the target

1. Download the file you want (the newest, or an older day) from the target.
2. Stop the app: `podman-compose -f tennis-compose.yaml down`.
3. Run the restore, with the file in the current folder:

```bash
podman run --rm -it --userns keep-id \
  -v /opt/container-data/tennis/data:/data -v "$PWD":/in:ro \
  ghcr.io/lyzio/tennistracker:latest python restore.py /in/tennis-20261202.tar.gz.age
```

It asks for the backup password and puts `tennis.db`, `vapid.pem` and `secret.key` in the data folder. Files that were there are kept
as `*.before-restore`. Start the app again. Everybody stays logged in, because `secret.key` is restored too.

After a **break-in**, add `--new-secret` (`... python restore.py --new-secret /in/<file>`): the login key is not restored, a new one
is made, and everybody has to log in again (PINs are not affected). Change the admin password too: start the app and
run the reset under **Forgotten admin password**.

Without the app, any computer with the free [age](https://age-encryption.org) tool can open a file:
`age -d -o backup.tar.gz tennis-20261202.tar.gz.age` (asks for the password), then `tar xzf backup.tar.gz`.

## Upgrading from the shared PIN

1. Back up the data folder.
2. In `tennis.env`, replace `PIN=` with `ADMIN_PASSWORD=` (at least 10 characters).
   Until you do, the old PIN works as the admin password.
3. `pull`, then `up -d --force-recreate`.
4. Do **First use** above. Matches and players are kept.

## Handy

* After editing `tennis.env`: `podman-compose -f tennis-compose.yaml up -d --force-recreate`.
* Push keys are made on first start in `data/vapid.pem`. Keep it with the database: if it is lost, everybody has to turn
  notifications on again. Push needs the server to reach the browsers' push services (Google, Mozilla, Apple, Microsoft) over HTTPS.
* Backups: a copy of the database is made every day in `/opt/container-data/tennis/data/backups/`. The last 14 days are kept
  (`BACKUP_DAYS=30` in `tennis.env` changes that). Restore: stop the container, copy a `tennis-YYYYMMDD.db` over
  `data/tennis.db` (remove `tennis.db-wal` and `tennis.db-shm` next to it), `sudo chown 1000:1000` it, start again.
  A copy on another machine: see **Backup off the server** above.
* Mails after a match: the result goes out about 10 minutes after the last point (so Undo still works), once. Results entered
  before this version are never mailed. The match page has "Send the result mail now".
* Player login stays 90 days, admin 12 hours. Wrong guesses are limited: 5 per 15 minutes and 20 per day per player.
* Save as app: Android/Chrome shows a button; on iPhone use Share → Add to Home Screen.

## Licence

TennisTracker is free software under the **GNU Affero General Public License v3.0** (see `LICENSE`). You may use, change and host it
yourself. If you run a changed version for other people over a network, the AGPL asks you to offer them your source code:
set `SOURCE_URL` in `tennis.env` to where it is, and the "Source code" link in the page footer points there.

Found a bug or have an idea? Open an issue at https://github.com/lyzio/TennisTracker/issues.

## Development

```bash
pip install -r requirements.txt
python -m unittest discover tests
cd app && DATA_DIR=/tmp/tennis ADMIN_PASSWORD=local-testing-only COOKIE_SECURE=0 gunicorn app:app
```
