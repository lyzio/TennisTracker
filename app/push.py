"""Web Push: keys, the allowed push services, and sending. Optional: off without PUBLIC_URL or pywebpush."""
import base64
import json
import os
from urllib.parse import urlsplit

try:
    from py_vapid import Vapid
    from pywebpush import WebPushException, webpush
    from cryptography.hazmat.primitives import serialization
except ImportError:                                  # the app still runs without push
    webpush = None

# Only the browsers' own push services. A device endpoint is a URL we post to, so it must not be anything else.
HOSTS = ("fcm.googleapis.com", "push.services.mozilla.com", "push.apple.com", "notify.windows.com")


def enabled(public_url):
    return webpush is not None and bool(public_url) and os.environ.get("PUSH", "1") != "0"


def allowed(endpoint):
    try:
        u = urlsplit(endpoint)
        host = u.hostname or ""
        port = u.port
    except ValueError:
        return False
    return (u.scheme == "https" and len(endpoint) <= 600 and port in (None, 443) and not u.username
            and any(host == h or host.endswith("." + h) for h in HOSTS))


def _key_path(data_dir):
    return os.path.join(data_dir, "vapid.pem")


def _vapid(data_dir):
    path = _key_path(data_dir)
    if os.path.exists(path):
        return Vapid.from_file(path)
    v = Vapid()
    v.generate_keys()
    v.save_key(path)
    os.chmod(path, 0o600)
    return v


def public_key(data_dir):
    """The key the browser needs to subscribe, as URL-safe base64."""
    raw = _vapid(data_dir).public_key.public_bytes(serialization.Encoding.X962,
                                                   serialization.PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def send(data_dir, sub, payload, subject):
    """'ok', 'gone' (the device unsubscribed, remove it) or 'fail'."""
    _vapid(data_dir)
    try:
        webpush({"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}},
                data=json.dumps(payload), vapid_private_key=_key_path(data_dir),
                vapid_claims={"sub": subject}, timeout=8, ttl=86400)
        return "ok"
    except WebPushException as e:
        code = getattr(getattr(e, "response", None), "status_code", None)
        return "gone" if code in (404, 410) else "fail"
    except Exception:
        return "fail"
