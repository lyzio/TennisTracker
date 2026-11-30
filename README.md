# TennisTracker

A small self-hosted tennis score tracker for a group of friends, behind one shared PIN.
Flask + SQLite in one container.

* Any number of players (singles).
* Live scoring, point by point or whole games, with undo. Or type in the result.
* Planned games with date, time and place.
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

# 3. PIN + start
[ -f tennis.env ] || cp tennis.env.example tennis.env
chmod 600 tennis.env
nano tennis.env                       # PIN=......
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

## Handy

* New PIN: edit `tennis.env`, then `podman-compose -f tennis-compose.yaml up -d --force-recreate` (logs out all devices).
* Backup (needs the `sqlite3` package): `sqlite3 /opt/container-data/tennis/data/tennis.db ".backup tennis-backup.db"`
* Login stays 90 days. 5 wrong PINs from one address (30 in total) block new logins for 15 minutes.
* Save as app: Android/Chrome shows a button; on iPhone use Share → Add to Home Screen.

## Development

```bash
pip install -r requirements.txt
python -m unittest discover tests
cd app && DATA_DIR=/tmp/tennis PIN=123456 COOKIE_SECURE=0 gunicorn app:app
```
