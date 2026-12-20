"""Phone alerts for big incidents and chosen tone-outs, shown by the ntfy app on a phone.

This service answers the ntfy app itself (server.py has the two addresses the app asks), so the
alert text only ever goes from this PC to the phone, over Tailscale when away from home. An iPhone
can only be woken up through Apple, so for each alert a wake-up ping holding nothing but a random id
goes through ntfy.sh to Apple; the iPhone then fetches the alert itself from this PC. That is the
same thing a self-hosted ntfy server does with its upstream-base-url setting.

Alerts can also go to the Bark iPhone app. Bark's server hands each alert to Apple, so it is encrypted
here first with a key only the phone has (Bark's Push Encryption): neither Bark nor Apple can read it.
"""

import base64
import hashlib
import json
import logging
import re
import secrets
import string
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.parse import urlsplit

import requests

from .config import Config
from .db import Database
from .tfr import TfrCheck

log = logging.getLogger(__name__)

TOPIC_PATTERN = re.compile(r"^[-_A-Za-z0-9]{1,64}$")
# Incident types the map has called by another name.
SAME_TYPE = {"vehicle crash": "mva"}
# ntfy shows these tag names as emoji in front of the title.
TAGS = {"mva": "car", "structure fire": "fire"}
# The ntfy app shows alerts this old when it is opened.
KEEP_S = 12 * 3600
# The same station toned out again this soon is the same tone-out.
PAGE_REPEAT_S = 120
# A call naming only a road in a watch zone this soon after the zone alerted is about the same thing.
ZONE_REPEAT_S = 600
# How loudly each kind of alert arrives in the Bark app. Critical Alerts sound even on silent and through
# Do Not Disturb (iOS asks once to allow them for Bark); time-sensitive ones show through Focus modes;
# the rest (medevac landings, 121.5, dongle problems, summaries, tests) are ordinary notifications.
BARK_LEVELS = {"zone": "critical", "incident": "timeSensitive", "page": "timeSensitive"}
# Seconds to wait for Bark's server or ntfy.sh to answer.
TIMEOUT_S = 15


def _host(url: str) -> str:
    """Only the server's name for the log: the rest of a Bark or ntfy address is the device key or topic."""
    return urlsplit(url).hostname or "the server"


def _hide(text, url: str, *secrets: str) -> str:
    """`text` (an error or a server's answer) with the address cut to its host and each secret starred out."""
    text = str(text).replace(url, _host(url))
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def _quote(text: str) -> str:
    text = " ".join(text.split())
    return repr(text if len(text) <= 200 else text[:199] + "…")


def _type(name: str | None) -> str:
    name = (name or "").strip().lower()
    return SAME_TYPE.get(name, name)


def bark_encrypt(payload: dict, key: str, mode: str) -> tuple[str, str]:
    """Encrypts a Bark push the way the Bark app decrypts it: AES with the key and IV read as text,
    GCM with the tag after the ciphertext, or CBC with PKCS7 padding. Returns (ciphertext, iv)."""
    # Imported here so a copy installed before Bark support still starts; only Bark needs it.
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    data = json.dumps(payload).encode()
    alphabet = string.ascii_letters + string.digits
    if mode.upper() == "GCM":
        iv = "".join(secrets.choice(alphabet) for _ in range(12))
        sealed = AESGCM(key.encode()).encrypt(iv.encode(), data, None)
    else:
        iv = "".join(secrets.choice(alphabet) for _ in range(16))
        padder = padding.PKCS7(128).padder()
        encryptor = Cipher(algorithms.AES(key.encode()), modes.CBC(iv.encode())).encryptor()
        sealed = encryptor.update(padder.update(data) + padder.finalize()) + encryptor.finalize()
    return base64.b64encode(sealed).decode(), iv


def bark_push(settings, title: str, message: str, priority: int | None = 3, click: str | None = None,
              session=None, level: str | None = None, what: str | None = None) -> bool:
    """Sends one push to the Bark app with the [alerts] settings, encrypted when a key is set.
    `level` is Bark's critical, timeSensitive, active or passive; without it, priority 4 and up is
    time-sensitive (shows through Focus modes). `what` names the push in the log ("zone alert <id>").
    Logs Bark's answer either way, never the device key or the encryption key; True when Bark took it."""
    what = what or f"push {title!r}"
    push = {"title": title, "body": message or title, "group": "SDRTrunk",
            "level": level or ("timeSensitive" if (priority or 3) >= 4 else "active")}
    if click:
        push["url"] = click
    key = settings.bark_key.strip()
    url = f"{settings.bark_server.rstrip('/')}/{key}"
    host = _host(url)

    def hide(text) -> str:
        return _hide(text, url, key, settings.bark_encryption_key)

    started = time.monotonic()
    try:
        if settings.bark_encryption_key:
            ciphertext, iv = bark_encrypt(push, settings.bark_encryption_key, settings.bark_encryption_mode)
            push = {"ciphertext": ciphertext, "iv": iv}
        reply = (session or requests).post(url, data=push, timeout=TIMEOUT_S)
    except Exception as e:
        hint = "; run install.bat to add it" if isinstance(e, ImportError) else ""
        log.warning("Phone alerts: sending %s to Bark at %s failed (%s: %s%s)", what, host, type(e).__name__,
                    hide(e), hint)
        return False
    took = time.monotonic() - started
    try:
        answer = reply.json()
    except ValueError:
        answer = None
    said = hide(answer.get("message") or "") if isinstance(answer, dict) else ""
    if not 200 <= reply.status_code < 300:
        log.warning("Phone alerts: sending %s to Bark at %s failed (HTTP %d%s, %.1f s)", what, host,
                    reply.status_code, f", Bark says {_quote(said)}" if said else "", took)
        return False
    if not isinstance(answer, dict) or "code" not in answer:
        log.warning("Phone alerts: Bark at %s answered %s with HTTP %d but not the expected answer: %s (%.1f s)",
                    host, what, reply.status_code, _quote(hide(reply.text)), took)
        return False
    if str(answer["code"]) != "200":
        log.warning("Phone alerts: Bark at %s did not take %s: code %s, Bark says %s (HTTP %d, %.1f s)",
                    host, what, hide(answer["code"]), _quote(said), reply.status_code, took)
        return False
    log.info("Phone alerts: Bark took %s (code 200, %.1f s)", what, took)
    return True


def wakeup_topic(base_url: str, topic: str) -> str:
    """The name the ntfy iPhone app listens on for wake-ups for a topic on another server."""
    return hashlib.sha256(f"{base_url.rstrip('/')}/{topic}".encode()).hexdigest()


class Alerter:
    def __init__(self, config: Config, db: Database, session=None):
        self.settings = config.alerts
        if not TOPIC_PATTERN.match(self.settings.topic) or self.settings.topic in ("api", "map"):
            raise ValueError(f"[alerts] topic {self.settings.topic!r}: use letters, digits, - and _ only")
        self.db = db
        self.base_url = self.settings.base_url.strip().rstrip("/")
        self.session = session or requests.Session()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="alerts")
        self.incident_types = {_type(t) for t in self.settings.incidents}
        # FAA TFRs over a zone: the zone alert then leaves out its prefix ("DRONE LAUNCH REQUESTED").
        self.tfr = TfrCheck(margin_minutes=self.settings.tfr_margin_minutes) if self.settings.tfr_check else None
        key = self.settings.bark_encryption_key
        if key and len(key) not in (16, 24, 32):
            raise ValueError("[alerts] bark_encryption_key must be 16, 24 or 32 characters, as in Bark's settings")
        if self.settings.bark_encryption_mode.upper() not in ("GCM", "CBC"):
            raise ValueError("[alerts] bark_encryption_mode must be GCM or CBC")
        if not self.base_url:
            log.warning("Phone alerts: set [alerts] base_url to this PC's address in the ntfy app, "
                        "or an iPhone only sees alerts when the app is opened")

    def stop(self) -> bool:
        """Sends the pings already handed off; any asked for afterwards are skipped (the alert itself is
        saved, and the ntfy app shows it when opened). True when done."""
        self._pool.shutdown(wait=True)
        return True

    def _submit(self, fn, *args):
        try:
            self._pool.submit(fn, *args)
        except RuntimeError:        # stopped: the transcriber is closing
            log.info("Phone alerts: closing, so no ping was sent for this alert")

    def flush(self):
        """Test helper: waits for wake-up pings already handed off."""
        self._pool.submit(lambda: None).result(timeout=30)

    # ---- what alerts

    def incident_call(self, call_id: int, incident_id: int, call_time: int, transcript: str | None):
        """A call was placed at an incident on the map."""
        if time.time() - call_time > self.settings.max_age_minutes * 60:
            return
        incident = self.db.get_incident(incident_id)
        if incident is None or incident["hidden"] or _type(incident["nature"]) not in self.incident_types:
            return
        if self.db.alerted(incident_id=incident_id, call_id=call_id, kind="incident"):
            return
        heard = (transcript or "").strip()
        if len(heard) > 240:
            heard = heard[:239] + "…"
        self.send("incident", incident["nature"], "\n".join(filter(None, (incident["label"], heard))),
                  tags=[TAGS.get(_type(incident["nature"]), "rotating_light")], priority=4,
                  click=f"{self.base_url}/map" if self.base_url else None,
                  incident_id=incident_id, call_id=call_id)

    def zone_call(self, zone, where: str, call: dict, incident: dict | None):
        """A call in a watch zone (zones.py). `incident` is the call's incident when that is in the zone:
        those alert once per incident; a call naming a road in the zone alerts unless the zone just did."""
        if time.time() - call["call_time"] > self.settings.max_age_minutes * 60:
            return
        if incident and self.db.alerted(incident_id=incident["id"], kind="zone"):
            return
        if not incident and self.db.alerted(page_label=zone.name, since=time.time() - ZONE_REPEAT_S, kind="zone"):
            return
        nature = (incident or {}).get("nature")
        what = nature or "Call near " + zone.name
        prefix, level, priority, note = zone.prefix, None, 5, ""
        if self.tfr and zone.prefix and zone.lat is not None:
            found = self.tfr.check(zone.lat, zone.lon, zone.radius_m, call["call_time"])
            if not found.ok:
                note = "TFR check unavailable (FAA site not reached). Check B4UFLY before flying."
            elif found.tfrs:
                # Still sent, but not as a launch: an ordinary time-sensitive alert saying why.
                prefix, level, priority = "", "timeSensitive", 4
                what += " (TFR active, no drone)"
                note = found.describe()
        title = " ".join(filter(None, (prefix, "-" if prefix else "", what)))
        heard = (call.get("transcript") or "").strip()
        if len(heard) > 240:
            heard = heard[:239] + "…"
        self.send("zone", title, "\n".join(filter(None, (where, heard, note))), tags=["rotating_light"],
                  priority=priority, click=f"{self.base_url}/map" if self.base_url else None, level=level,
                  incident_id=incident["id"] if incident else None, call_id=call["id"], page_label=zone.name)

    def page(self, page: dict):
        """A tone-out came in from SDRTrunk."""
        label = page.get("label") or ""
        stations = [s.strip().lower() for s in self.settings.stations if s and s.strip()]
        if not label or not any(s in label.lower() for s in stations):
            return
        page_time = page.get("page_time") or time.time()
        if time.time() - page_time > self.settings.max_age_minutes * 60:
            return
        if self.db.alerted(page_label=label, since=time.time() - PAGE_REPEAT_S, kind="page"):
            return
        tones = f"{page['tone_a']:g}" + (f" / {page['tone_b']:g}" if page.get("tone_b") else "") + " Hz"
        at = datetime.fromtimestamp(page_time).strftime("%H:%M")
        where = page.get("channel") or page.get("system_label")
        self.send("page", f"Tone-out: {label}", ", ".join(filter(None, (f"{at} tones {tones}", where))),
                  tags=["loudspeaker"], priority=4, page_id=page.get("id"), page_label=label)

    # ---- sending

    def send(self, kind: str, title: str, message: str, tags: list[str] | None = None, priority: int = 3,
             click: str | None = None, level: str | None = None, **refs) -> dict:
        alert = {"id": "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(12)),
                 "time": int(time.time()), "kind": kind, "title": title, "message": message,
                 "tags": ",".join(tags or []), "priority": priority, "click": click, **refs}
        if level:
            alert["level"] = level  # Bark level for this one alert, instead of the one for its kind
        self.db.add_alert(alert)
        log.info("Phone alert: %s: %s [%s alert %s]", title, message.replace("\n", " / "), kind, alert["id"])
        if self.base_url and self.settings.wakeup_url:
            self._submit(self._wake, alert)
        if self.settings.bark_key:
            self._submit(self._bark, alert)
        return self.to_ntfy(alert)

    def _bark(self, alert: dict):
        bark_push(self.settings, alert["title"], alert["message"], alert["priority"], alert["click"], self.session,
                  level=alert.get("level") or BARK_LEVELS.get(alert["kind"], "active"),
                  what=f"{alert['kind']} alert {alert['id']}")

    def _wake(self, alert: dict):
        """The iPhone wake-up through ntfy.sh. Logs its answer, never the topic (only the server's name)."""
        topic = wakeup_topic(self.base_url, self.settings.topic)
        url = f"{self.settings.wakeup_url.rstrip('/')}/{topic}"
        host, what = _host(url), f"{alert['kind']} alert {alert['id']}"
        started = time.monotonic()
        try:
            reply = self.session.post(url, data=b"", headers={"X-Poll-ID": alert["id"]}, timeout=TIMEOUT_S)
        except Exception as e:
            log.warning("Phone alerts: the iPhone wake-up ping for %s via %s failed (%s: %s); the alert shows "
                        "when the app is opened", what, host, type(e).__name__,
                        _hide(e, url, topic, self.settings.topic))
            return
        took = time.monotonic() - started
        if not 200 <= reply.status_code < 300:
            log.warning("Phone alerts: the iPhone wake-up ping for %s via %s failed (HTTP %d, %.1f s); the alert "
                        "shows when the app is opened", what, host, reply.status_code, took)
            return
        log.info("Phone alerts: ntfy wake-up for %s sent via %s (HTTP %d, %.1f s)", what, host, reply.status_code,
                 took)

    # ---- what the ntfy app reads

    def messages(self, since: str | None = None, alert_id: str | None = None) -> list[dict]:
        oldest = time.time() - KEEP_S
        if alert_id:
            rows = self.db.alerts(oldest, alert_id=alert_id)
        elif since and since.isdigit():
            rows = self.db.alerts(max(oldest, int(since)))
        elif since and since != "all":
            rows = self.db.alerts(oldest, after_id=since)
        else:
            rows = self.db.alerts(oldest)
        return [self.to_ntfy(row) for row in rows]

    def to_ntfy(self, alert: dict) -> dict:
        message = {"id": alert["id"], "time": alert["time"], "event": "message", "topic": self.settings.topic,
                   "title": alert["title"], "message": alert["message"] or "", "priority": alert["priority"] or 3}
        if alert["tags"]:
            message["tags"] = alert["tags"].split(",")
        if alert["click"]:
            message["click"] = alert["click"]
        return message
