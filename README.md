# TennisTracker

A small self-hosted tennis score tracker for a group of friends.
Flask + SQLite in one container.

* Any number of players (singles).
* Personal login: nickname + 6-digit PIN, with an optional name shown to others. `/admin` (password) manages the players.
* Only the two players in a match, and the admin, can change it.
* Optional mail: PIN links, and game invitations with calendar file and accept/decline.
* Live scoring, point by point or whole games, with undo. Or type in the result.
* Planned games with date, time and place, an "Add to calendar" button, and a reminder mail the day before (with the calendar file).
* After a match: result mail to both players, and a choice of who books the next game (loser, winner, take turns or nobody),
  with an automatic "Don't forget to book the next tennis match" reminder after 3, 7 or 14 days.
* Date suggestions, like Doodle: suggest days (optionally "after 18:00"), the other player marks which work,
  and either one books the real time and place, which sends the invitation.
* Set point and match point notices while scoring; serve and break point statistics, win streaks, a progress chart and seasons.
* A daily backup of the database.
* Notifications (Web Push) on phones and computers where the app is saved: results, reminders, invitations, date suggestions,
  the day before, and "time to get ready" a chosen time before a game (30 min to 3 h). Per player and per kind, set under Me.
  Needs `PUBLIC_URL` (HTTPS). On iPhone the site must be added to the Home Screen first. Turn off for everyone with `PUSH=0`.
* Rackets per player (with when they were strung), chosen per match, with statistics per racket.
* "I can't come" (cancels the game and suggests new days), saved places, court cost with a running balance, surface and match type.
* Links to recordings on each match.
* Head-to-head between any two players, a table and a who-beats-whom grid.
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
* Mails after a match: the result goes out about 10 minutes after the last point (so Undo still works), once. Results entered
  before this version are never mailed. The match page has "Send the result mail now".
* Player login stays 90 days, admin 12 hours. Wrong guesses are limited: 5 per 15 minutes and 20 per day per player.
* Save as app: Android/Chrome shows a button; on iPhone use Share → Add to Home Screen.

## Development

```bash
pip install -r requirements.txt
python -m unittest discover tests
cd app && DATA_DIR=/tmp/tennis ADMIN_PASSWORD=local-testing-only COOKIE_SECURE=0 gunicorn app:app
```
