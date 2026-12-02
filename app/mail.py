"""Outgoing mail over SMTP, and calendar files. Mail is optional."""
import datetime as dt
import os
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path
from zoneinfo import ZoneInfo

HOST = os.environ.get("SMTP_HOST", "").strip()
PORT = int(os.environ.get("SMTP_PORT") or 587)
USER = os.environ.get("SMTP_USER", "").strip()
PASSWORD = os.environ.get("SMTP_PASS", "")
SENDER = os.environ.get("MAIL_FROM", "").strip()
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").strip().rstrip("/")
# "starttls" (default), "ssl" (port 465) or "none" (only for a relay on the same machine).
SECURITY = os.environ.get("SMTP_SECURITY", "").strip().lower() or ("ssl" if PORT == 465 else "starttls")
TZ = ZoneInfo(os.environ.get("TZ") or "Europe/Stockholm")


def enabled():
    return bool(HOST and SENDER and PUBLIC_URL)


def valid_address(a):
    return len(a) <= 120 and bool(re.fullmatch(r"[^@\s,;<>()\"\\]+@[^@\s,;<>()\"\\]+\.[^@\s,;<>()\"\\]+", a))


LOGO = (Path(__file__).parent / "static" / "logo-mail.png").read_bytes()


def feed(name, events):
    """One calendar with many events, for a subscription. `events` are argument tuples for calendar()."""
    body = []
    for args in events:
        text = calendar(*args)
        body.append(text[text.index("BEGIN:VEVENT"):text.index("END:VEVENT") + len("END:VEVENT")])
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//TennisTracker//EN", "METHOD:PUBLISH",
             f"X-WR-CALNAME:{_escape(name)}", "REFRESH-INTERVAL;VALUE=DURATION:PT6H", "X-PUBLISHED-TTL:PT6H"]
    return "\r\n".join(map(_fold, lines)) + "\r\n" + "\r\n".join(body + ["END:VCALENDAR"]) + "\r\n"


def message(to, subject, text, ics=None, cancel=False, html=None):
    """`html` is a function that gets the logo's Content-ID and returns the page."""
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = SENDER, to, subject
    m.set_content(text)
    if html:
        cid = make_msgid(domain="tennis")
        m.add_alternative(html(cid[1:-1]), subtype="html")
        # The logo travels inside the mail, so nothing is fetched when it is opened.
        m.get_payload()[1].add_related(LOGO, maintype="image", subtype="png", cid=cid,
                                       disposition="inline", filename="logo.png")
    if ics:
        m.add_attachment(ics.encode(), maintype="text", subtype="calendar", filename="tennis.ics",
                         params={"method": "CANCEL" if cancel else "PUBLISH", "charset": "utf-8"})
    return m


def describe(e):
    """The server's own words, plus where to look."""
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        code, reply = next(iter(e.recipients.values()), (0, b""))
    else:
        code, reply = getattr(e, "smtp_code", None), getattr(e, "smtp_error", None)
    if isinstance(reply, bytes):
        reply = reply.decode(errors="replace")
    text = f"{code} {reply}" if code else str(e)
    hint = ""
    if isinstance(e, smtplib.SMTPAuthenticationError):
        hint = (" The server's IP address must be allowed in Brevo (Security > Authorized IPs)."
                if code == 525 else " Check SMTP_USER and SMTP_PASS.")
    elif isinstance(e, smtplib.SMTPSenderRefused):
        hint = " Check that MAIL_FROM is an allowed sender."
    elif isinstance(e, ssl.SSLError):
        hint = " Check SMTP_PORT and SMTP_SECURITY."
    elif isinstance(e, OSError) and not isinstance(e, smtplib.SMTPException):
        hint = " Check SMTP_HOST and SMTP_PORT."
    return f"{type(e).__name__}: {text[:300]}.{hint}"


def send(messages, errors=None):
    """Send over one connection. Returns the addresses that failed; reasons go into `errors`."""
    errors = [] if errors is None else errors
    failed = []
    try:
        context = ssl.create_default_context()
        if SECURITY == "ssl":
            smtp = smtplib.SMTP_SSL(HOST, PORT, timeout=10, context=context)
        else:
            smtp = smtplib.SMTP(HOST, PORT, timeout=10)
        with smtp:
            if SECURITY == "starttls":
                smtp.starttls(context=context)
            if USER:
                smtp.login(USER, PASSWORD)
            for m in messages:
                try:
                    smtp.send_message(m)
                except smtplib.SMTPException as e:
                    errors.append(describe(e))
                    print(f"mail: {errors[-1]}", flush=True)
                    failed.append(str(m["To"]))
    except (OSError, smtplib.SMTPException) as e:
        errors.append(describe(e))
        print(f"mail: {errors[-1]}", flush=True)
        return [str(m["To"]) for m in messages]
    return failed


def _escape(s):
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")


def _fold(line):
    """iCalendar lines may be at most 75 bytes."""
    out, cur = [], ""
    for ch in line:
        if len((cur + ch).encode()) > 73:
            out.append(cur)
            cur = " " + ch
        else:
            cur += ch
    return "\r\n".join(out + [cur])


def calendar(uid, sequence, date, clock, summary, place, description, cancel=False, minutes=90):
    """An event of `minutes` (the booked time), or an all-day event when no time is set."""
    day = dt.date.fromisoformat(date)
    stamp = "%Y%m%dT%H%M%SZ"
    if clock:
        start = dt.datetime.combine(day, dt.time.fromisoformat(clock), TZ).astimezone(dt.timezone.utc)
        when = [f"DTSTART:{start.strftime(stamp)}",
                f"DTEND:{(start + dt.timedelta(minutes=minutes)).strftime(stamp)}"]
    else:
        when = [f"DTSTART;VALUE=DATE:{day:%Y%m%d}", f"DTEND;VALUE=DATE:{day + dt.timedelta(days=1):%Y%m%d}"]
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//TennisTracker//EN",
             f"METHOD:{'CANCEL' if cancel else 'PUBLISH'}", "BEGIN:VEVENT",
             f"UID:{uid}", f"SEQUENCE:{sequence}",
             f"DTSTAMP:{dt.datetime.now(dt.timezone.utc).strftime(stamp)}", *when,
             f"SUMMARY:{_escape(summary)}", f"LOCATION:{_escape(place)}", f"DESCRIPTION:{_escape(description)}",
             f"STATUS:{'CANCELLED' if cancel else 'CONFIRMED'}", "END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(map(_fold, lines)) + "\r\n"
