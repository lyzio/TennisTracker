# Authelia in front of the admin page (optional)

Two locks on `/admin`: first Authelia (with a second factor), then the app's own admin password.
Players, mail links and calendar links do not go through Authelia. Without this, nothing changes.

You need an [Authelia](https://www.authelia.com/) (4.38 or newer) that already works with your web proxy.
Installing Authelia is not covered here.

The examples follow Authelia's own guides but have **not been run** yet, so check your proxy's config before reloading
and do the test in step 3.

| Web proxy | File | Tried with a real Authelia? |
|---|---|---|
| Caddy | [`tennis.caddy`](tennis.caddy) | no |
| nginx | [`nginx.conf`](nginx.conf) | no |
| Traefik | [`traefik.yml`](traefik.yml) | no |

## 1. Tell Authelia to ask for a second factor

In Authelia's `configuration.yml`, add this under `access_control` -> `rules`. Put it **above** any wider rule for the
same address (the first rule that matches wins). Then restart Authelia.

```yaml
- domain: 'tennis.example.com'
  resources:
    - '^/admin([/?].*)?$'
  policy: 'two_factor'
```

Also check that Authelia's `session` -> `cookies` has a `domain` that covers your tennis address
(`example.com` covers `tennis.example.com`).

## 2. Tell your web proxy

Copy the file for your proxy and replace the names listed at its top. Check the config, then reload.
The details of each proxy are in Authelia's own guides:
[Caddy](https://www.authelia.com/integration/proxies/caddy/),
[nginx](https://www.authelia.com/integration/proxies/nginx/),
[Traefik](https://www.authelia.com/integration/proxies/traefik/).

## 3. Test it

In a private window:

1. `https://tennis.example.com/admin` shows Authelia, asks for the second factor, then shows the admin password page.
2. `https://tennis.example.com/%61dmin/login` also shows Authelia (the same address written another way).
3. `https://tennis.example.com/login` shows the player login, without Authelia.

If 1 or 2 shows the admin page without Authelia first, the setup is not protecting it.

## Good to know

* Authelia guards the door to `/admin`. Once logged in as admin, the app keeps you admin for 12 hours, also on other pages.
  Log out when you are done.
* If the Authelia session runs out while the admin page is open, the next button press may not be saved. Reload and do it again.
* If Authelia is down, `/admin` cannot be reached through the web proxy. The players are not affected.
* The app must only be reachable through the web proxy (the compose file binds it to `127.0.0.1`), or Authelia can be walked around.
