"""Outgoing mail over SMTP, and calendar files. Mail is optional."""
import datetime as dt
import os
import re
import smtplib
import ssl
from email.message import EmailMessage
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


def message(to, subject, text, ics=None, cancel=False):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = SENDER, to, subject
    m.set_content(text)
    if ics:
        m.add_attachment(ics.encode(), maintype="text", subtype="calendar", filename="tennis.ics",
                         params={"method": "CANCEL" if cancel else "PUBLISH", "charset": "utf-8"})
    return m


def send(messages):
    """Send over one connection. Returns the addresses that failed."""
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
                    print(f"mail: could not send: {type(e).__name__}", flush=True)
                    failed.append(str(m["To"]))
    except (OSError, smtplib.SMTPException) as e:
        print(f"mail: {type(e).__name__}: {e}", flush=True)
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


def calendar(uid, sequence, date, clock, summary, place, description, cancel=False):
    """A 90 minute event, or an all-day event when no time is set."""
    day = dt.date.fromisoformat(date)
    stamp = "%Y%m%dT%H%M%SZ"
    if clock:
        start = dt.datetime.combine(day, dt.time.fromisoformat(clock), TZ).astimezone(dt.timezone.utc)
        when = [f"DTSTART:{start.strftime(stamp)}",
                f"DTEND:{(start + dt.timedelta(minutes=90)).strftime(stamp)}"]
    else:
        when = [f"DTSTART;VALUE=DATE:{day:%Y%m%d}", f"DTEND;VALUE=DATE:{day + dt.timedelta(days=1):%Y%m%d}"]
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//TennisTracker//EN",
             f"METHOD:{'CANCEL' if cancel else 'PUBLISH'}", "BEGIN:VEVENT",
             f"UID:{uid}", f"SEQUENCE:{sequence}",
             f"DTSTAMP:{dt.datetime.now(dt.timezone.utc).strftime(stamp)}", *when,
             f"SUMMARY:{_escape(summary)}", f"LOCATION:{_escape(place)}", f"DESCRIPTION:{_escape(description)}",
             f"STATUS:{'CANCELLED' if cancel else 'CONFIRMED'}", "END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(map(_fold, lines)) + "\r\n"
