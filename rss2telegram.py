#!/usr/bin/env python3
"""
rss2telegram - forward new RSS/Atom items to Telegram channels.

Runs as one long-lived process (systemd service). All state lives in memory
and is written to a JSON file only every N minutes (if something changed) and
on clean shutdown, to keep disk writes minimal.

Power-loss rule: the state file carries a "clean" flag. It is set to false at
startup and to true on clean shutdown. If the flag is false at the next start
(power cut, kill -9) or the file is corrupt, every feed is "baselined": all
current items are marked as seen WITHOUT sending, so nothing is posted twice.

Monitoring (needs admin_chat_id): silent summaries a few times a day, and an
immediate alert when a feed fails several rounds in a row (plus a recovery note).

Modes:
  (no option)    run the forwarder
  --check        fetch every feed once and print a report (no state, no sending)
  --find-ids     list chats the bot has recently seen (to find channel/chat IDs)
  --test-admin   send a test message to admin_chat_id
"""

import argparse
import datetime as dt
import json
import logging
import os
import random
import signal
import sys
import threading
import time
import tomllib
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import feedparser
import requests

log = logging.getLogger("rss2tg")

STATE_VERSION = 1
PRUNE_AFTER_DAYS = 90          # forget an item only if older than this AND no longer in the feed
DEFAULT_CONFIG = "/opt/rss2telegram/config.toml"
TELEGRAM_API = "https://api.telegram.org"

DEFAULTS = {
    "poll_interval_seconds": 300,    # how often each feed is checked
    "jitter_seconds": 30,            # random extra delay, so we don't hit sites on the exact minute
    "state_flush_minutes": 30,       # write state to disk at most this often (only if changed)
    "request_timeout_seconds": 20,
    "send_delay_seconds": 3.5,       # pause between Telegram messages (stays under channel rate limit)
    "max_new_per_run": 30,           # safety valve: if more new items than this show up at once, send only the newest N
    "user_agent": "rss2telegram/1.0 (personal feed forwarder)",
    "state_file": "/var/lib/rss2telegram/state.json",
    "timezone": "Europe/Amsterdam",
    "summary_times": ["07:30", "12:30", "17:30", "22:00"],   # local time; [] disables summaries
    "alert_after_failures": 3,       # consecutive failed rounds before an alert is sent
}


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

def load_config(path):
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as e:
        sys.exit(f"Cannot read config {path}: {e}")

    tg = raw.get("telegram", {})
    if not tg.get("bot_token"):
        sys.exit("Config error: [telegram] bot_token is missing")

    channels = raw.get("channels", {})
    feeds = raw.get("feeds", [])
    if not channels:
        sys.exit("Config error: no [channels.xxx] sections defined")
    if not feeds:
        sys.exit("Config error: no [[feeds]] defined")

    for name, ch in channels.items():
        if "chat_id" not in ch:
            sys.exit(f"Config error: channel '{name}' has no chat_id")

    seen_ids = set()
    for fd in feeds:
        for key in ("id", "name", "url", "channels"):
            if key not in fd:
                sys.exit(f"Config error: a feed is missing '{key}': {fd}")
        if fd["id"] in seen_ids:
            sys.exit(f"Config error: duplicate feed id '{fd['id']}'")
        seen_ids.add(fd["id"])
        for ch in fd["channels"]:
            if ch not in channels:
                sys.exit(f"Config error: feed '{fd['id']}' uses unknown channel '{ch}'")

    for fd in feeds:
        for key in ("include", "exclude"):
            val = fd.get(key, [])
            if not isinstance(val, list) or not all(isinstance(w, str) for w in val):
                sys.exit(f"Config error: feed '{fd['id']}': '{key}' must be a list of words, "
                         f"e.g. {key} = [\"word\", \"other\"]")

    for fd in feeds:
        se = fd.get("send_existing", False)
        if not (isinstance(se, bool) or (isinstance(se, int) and se >= 0)):
            sys.exit(f"Config error: feed '{fd['id']}': send_existing must be true, false or a number (e.g. 10)")

    settings = {**DEFAULTS, **raw.get("settings", {})}
    try:
        tz = ZoneInfo(settings["timezone"])
    except (ZoneInfoNotFoundError, ValueError):
        sys.exit(f"Config error: unknown timezone '{settings['timezone']}' (example: Europe/Amsterdam)")
    times = []
    for t in settings["summary_times"]:
        try:
            times.append(dt.datetime.strptime(str(t), "%H:%M").time())
        except ValueError:
            sys.exit(f"Config error: summary_times entry '{t}' is not HH:MM")

    return {
        "token": tg["bot_token"],
        "admin_chat_id": tg.get("admin_chat_id") or None,   # 0 or missing = disabled
        "s": settings,
        "tz": tz,
        "summary_times": sorted(times),
        "channels": channels,
        "feeds": feeds,
    }


# --------------------------------------------------------------------------
# Telegram
# --------------------------------------------------------------------------

class TelegramError(Exception):
    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


class Telegram:
    def __init__(self, token, timeout):
        self.base = f"{TELEGRAM_API}/bot{token}"
        self.timeout = timeout
        self.session = requests.Session()
        # Fresh connection for every call. Reusing a keep-alive connection that sat idle for
        # minutes or hours gets reset by Telegram or the router, so the first send after a quiet
        # period failed with ConnectionError. Retrying a send could post twice; not reusing is safe.
        self.session.headers["Connection"] = "close"

    def call(self, method, **payload):
        try:
            r = self.session.post(f"{self.base}/{method}", json=payload, timeout=self.timeout)
        except requests.RequestException as e:
            # Never include str(e): it contains the URL, and the URL contains the bot token.
            raise TelegramError(f"{method}: network error ({type(e).__name__})")
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code == 200 and data.get("ok"):
            return data.get("result")
        retry = (data.get("parameters") or {}).get("retry_after")
        raise TelegramError(f"{method}: HTTP {r.status_code} {data.get('description', '')}".strip(), retry)

    def send(self, chat_id, text, silent=False):
        # Link preview stays enabled: Telegram builds it from the URL in the text.
        return self.call("sendMessage", chat_id=chat_id, text=text, disable_notification=silent)


# --------------------------------------------------------------------------
# State (in memory, flushed to disk occasionally)
# --------------------------------------------------------------------------

class State:
    def __init__(self, path):
        self.path = Path(path)
        self.data = {"version": STATE_VERSION, "clean": False, "feeds": {}}
        self.dirty = False
        self.status = "first"   # first | clean | unclean | corrupt

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            if d.get("version") != STATE_VERSION or not isinstance(d.get("feeds"), dict):
                raise ValueError("unexpected structure")
            self.data = d
            self.status = "clean" if d.get("clean") is True else "unclean"
        except FileNotFoundError:
            self.status = "first"
        except (OSError, ValueError) as e:
            log.warning("State file unreadable (%s); starting fresh", e)
            self.status = "corrupt"

    def save(self, clean):
        """Atomic write: temp file + rename, so a power cut cannot leave a half-written file."""
        self.data["clean"] = clean
        self.data["saved_at"] = int(time.time())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        self.dirty = False

    def feed(self, feed_id):
        return self.data["feeds"].setdefault(
            feed_id, {"seen": {}, "etag": None, "modified": None, "baselined": False})


# --------------------------------------------------------------------------
# Fetching
# --------------------------------------------------------------------------

def fetch_feed(http, url, timeout, etag=None, modified=None):
    """Return (entries, etag, modified). entries is None if the server says 'not modified'."""
    headers = {}
    if etag:
        headers["If-None-Match"] = etag
    if modified:
        headers["If-Modified-Since"] = modified
    r = http.get(url, headers=headers, timeout=timeout)
    if r.status_code == 304:
        return None, etag, modified
    r.raise_for_status()
    parsed = feedparser.parse(r.content)
    if not parsed.entries:
        raise ValueError("no items found in feed")
    return parsed.entries, r.headers.get("ETag"), r.headers.get("Last-Modified")


def entry_key(entry):
    # Dates are deliberately ignored (two of the feeds have broken pubDate fields).
    return entry.get("id") or entry.get("link") or entry.get("title")


# --------------------------------------------------------------------------
# The forwarder
# --------------------------------------------------------------------------

def new_stats():
    return {
        "consecutive_failures": 0, "last_ok": None, "last_error": None, "alerted": False,
        # counters for the next summary (reset after each summary that was delivered)
        "win_sent": 0, "win_filtered": 0, "win_fetches": 0, "win_failures": 0,
    }


def passes_filter(feed, entry):
    """Optional per-feed word filters, matched (case-insensitive) against title and categories."""
    include, exclude = feed.get("include"), feed.get("exclude")
    if not include and not exclude:
        return True
    parts = [entry.get("title") or ""] + [t.get("term") or "" for t in entry.get("tags", [])]
    hay = " ".join(parts).lower()
    if exclude and any(w.lower() in hay for w in exclude):
        return False
    if include and not any(w.lower() in hay for w in include):
        return False
    return True


def fmt_duration(seconds):
    m = int(seconds // 60)
    d, rest = divmod(m, 1440)
    h, m = divmod(rest, 60)
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m:02d}m"
    return f"{m}m"


class Forwarder:
    def __init__(self, cfg, state, tg, stop):
        self.cfg = cfg
        self.s = cfg["s"]
        self.state = state
        self.tg = tg
        self.stop = stop
        self.http = requests.Session()
        self.http.headers["User-Agent"] = self.s["user_agent"]
        self.http.headers["Connection"] = "close"   # feeds are polled minutes apart: keep-alive only causes stale connections
        self.stats = {f["id"]: new_stats() for f in cfg["feeds"]}
        self.tz = cfg["tz"]
        self.started = time.time()
        self.window_start = self.started    # start of the period the next summary covers
        self.force_baseline = set()     # feed ids to baseline on their next successful fetch
        self.delivered = {}             # (feed_id, key) -> channels already posted to (memory only)
        self.retrying = set()           # (feed_id, key) of items whose last send failed (for the log)

    # ---- helpers ----

    def send(self, chat_id, text, silent=False):
        try:
            return self.tg.send(chat_id, text, silent)
        except TelegramError as e:
            if e.retry_after and e.retry_after <= 60 and not self.stop.is_set():
                log.warning("Telegram rate limit, waiting %ss", e.retry_after)
                self.stop.wait(e.retry_after + 1)
                return self.tg.send(chat_id, text, silent)
            raise

    def notify_admin(self, text, silent=True):
        """Message to your private chat. Returns True if it was delivered."""
        chat = self.cfg["admin_chat_id"]
        if not chat:
            return False
        try:
            self.tg.send(chat, text, silent=silent)
            return True
        except TelegramError as e:
            log.warning("Could not notify admin: %s", e)
            return False

    def record_failure(self, feed, error, item=None):
        st = self.stats[feed["id"]]
        st["win_failures"] += 1
        st["consecutive_failures"] += 1
        st["last_error"] = f"{type(error).__name__}: {error}"
        n = st["consecutive_failures"]
        if n == 1 or n % 12 == 0:      # keep the log sparse
            where = f" (while sending: {item})" if item else ""
            log.warning("%s: failure #%d in a row: %s%s", feed["name"], n, st["last_error"], where)
        # One alert per outage. If the alert itself cannot be delivered, try again next failure.
        if n >= self.s["alert_after_failures"] and not st["alerted"]:
            text = f"\u26a0\ufe0f {feed['name']}: {n} failed rounds in a row.\nLast error: {st['last_error'][:200]}"
            if self.notify_admin(text, silent=False):
                st["alerted"] = True

    def round_ok(self, feed):
        """A feed round finished without any fetch or delivery problem."""
        st = self.stats[feed["id"]]
        st["consecutive_failures"] = 0
        st["last_ok"] = time.time()
        st["last_error"] = None
        if st["alerted"]:
            st["alerted"] = False
            self.notify_admin(f"\u2705 {feed['name']}: working again.", silent=False)

    # ---- one feed, one round ----

    def process_feed(self, feed):
        fid = feed["id"]
        fs = self.state.feed(fid)
        st = self.stats[fid]
        st["win_fetches"] += 1

        try:
            entries, etag, modified = fetch_feed(
                self.http, feed["url"], self.s["request_timeout_seconds"],
                fs.get("etag"), fs.get("modified"))
        except Exception as e:      # one broken feed must never stop the others
            self.record_failure(feed, e)
            return
        fs["etag"], fs["modified"] = etag, modified
        if entries is None:         # 304 Not Modified
            self.round_ok(feed)
            return

        now = int(time.time())
        seen = fs["seen"]
        items = [(entry_key(e), e) for e in entries if entry_key(e)]

        # Items still listed in the feed get a fresh timestamp (protects them from pruning).
        for k, _ in items:
            if k in seen:
                seen[k] = now
        new_items = [(k, e) for k, e in items if k not in seen]

        cap = self.s["max_new_per_run"]
        first_fetch = not fs.get("baselined")
        want_existing = feed.get("send_existing", False)

        if first_fetch and want_existing and fid not in self.force_baseline and new_items:
            # Opt-in: post what is in the feed right now (all of it, or the newest N). This never
            # applies after an unclean shutdown (force_baseline), where duplicates are the risk.
            fs["baselined"] = True
            self.state.dirty = True
            keep = len(new_items) if want_existing is True else want_existing
            for k, _ in new_items[keep:]:
                seen[k] = now
            new_items = new_items[:keep]
            cap = len(new_items)        # deliberate, so the safety valve below must not cut it
            log.info("%s: first fetch, sending %d existing items", feed["name"], len(new_items))
        # Baseline: first fetch of a feed, or after an unclean shutdown -> mark seen, send nothing.
        elif first_fetch or fid in self.force_baseline:
            for k, _ in new_items:
                seen[k] = now
            fs["baselined"] = True
            self.force_baseline.discard(fid)
            self.state.dirty = True
            log.info("%s: baselined %d items (nothing sent)", feed["name"], len(new_items))
            self.prune(fs, now)
            self.round_ok(feed)
            return

        new_items.reverse()         # feeds list newest first; we post oldest first
        if len(new_items) > cap:
            skipped = new_items[:-cap]
            new_items = new_items[-cap:]
            for k, _ in skipped:
                seen[k] = now
            self.state.dirty = True
            log.warning("%s: %d new items at once; marked %d older ones as seen without sending",
                        feed["name"], len(new_items) + len(skipped), len(skipped))

        ok = True
        for k, e in new_items:
            if self.stop.is_set():
                break
            if k in seen:           # duplicate key within the same feed
                continue
            if not passes_filter(feed, e):
                seen[k] = now       # filtered out: remember it, never send it
                st["win_filtered"] += 1
                self.state.dirty = True
                continue
            if not self.deliver(feed, k, e):
                # Keep order: retry this item (and the rest) next round. Forget the ETag, or the
                # server would answer "304 not modified" and the retry would never happen.
                fs["etag"] = fs["modified"] = None
                ok = False
                break
        self.prune(fs, now)
        if ok:
            self.round_ok(feed)

    def deliver(self, feed, key, entry):
        """Post one item to all channels of the feed. True on success."""
        fid = feed["id"]
        fs = self.state.feed(fid)
        title = " ".join((entry.get("title") or "").split())
        link = (entry.get("link") or "").strip()

        if not link:
            log.warning("%s: item without link skipped: %s", feed["name"], title)
            fs["seen"][key] = int(time.time())
            self.state.dirty = True
            return True

        tag = feed.get("tag", "").strip()
        text = "\n".join(p for p in (f"{tag} {title}".strip(), link) if p)

        done = self.delivered.setdefault((fid, key), set())
        for ch in feed["channels"]:
            if ch in done:
                continue
            try:
                self.send(self.cfg["channels"][ch]["chat_id"], text)
            except TelegramError as e:
                self.retrying.add((fid, key))
                self.record_failure(feed, e, f"{title} -> channel '{ch}'")
                return False
            done.add(ch)
            self.stop.wait(self.s["send_delay_seconds"])

        fs["seen"][key] = int(time.time())
        self.delivered.pop((fid, key), None)
        self.state.dirty = True
        self.stats[fid]["win_sent"] += 1
        retried = (fid, key) in self.retrying
        self.retrying.discard((fid, key))
        log.info("%s: sent%s: %s", feed["name"], " (after earlier failure)" if retried else "", title)
        return True

    def prune(self, fs, now):
        """Forget items that are old AND no longer listed (listed ones were refreshed above)."""
        cutoff = now - PRUNE_AFTER_DAYS * 86400
        old = [k for k, t in fs["seen"].items() if t < cutoff]
        for k in old:
            del fs["seen"][k]
        if old:
            self.state.dirty = True

    # ---- summaries ----

    def next_summary_after(self, now_dt):
        times = self.cfg["summary_times"]
        if not times or not self.cfg["admin_chat_id"]:
            return None
        for day in range(3):
            d = (now_dt + dt.timedelta(days=day)).date()
            for t in times:
                cand = dt.datetime.combine(d, t, tzinfo=self.tz)
                if cand > now_dt:
                    return cand
        return None

    def build_summary(self, label):
        now = time.time()
        lines = [f"\U0001F4F0 rss2telegram summary {label}",
                 f"covers the last {fmt_duration(now - self.window_start)}", ""]
        total = 0
        for f in self.cfg["feeds"]:
            st = self.stats[f["id"]]
            total += st["win_sent"]
            parts = [f"{st['win_sent']} sent"]
            if st["win_filtered"]:
                parts.append(f"{st['win_filtered']} filtered")
            if st["win_failures"]:
                parts.append(f"{st['win_failures']} errors in {st['win_fetches']} rounds")
            failing = st["consecutive_failures"] > 0
            line = f"{chr(0x26a0) + chr(0xfe0f) + ' ' if failing else ''}{f['name']}: {', '.join(parts)}"
            if failing:
                line += f"\n   still failing: {(st['last_error'] or '?')[:100]}"
            lines.append(line)
        tracked = sum(len(fs["seen"]) for fs in self.state.data["feeds"].values())
        try:
            size = f"{os.path.getsize(self.state.path) / 1024:.0f} KB"
        except OSError:
            size = "not written yet"
        lines += ["", f"Total sent: {total}",
                  f"Up for {fmt_duration(now - self.started)}; tracking {tracked} items (state file {size})"]
        return "\n".join(lines)

    def send_summary(self, scheduled):
        if self.notify_admin(self.build_summary(scheduled.strftime("%H:%M")), silent=True):
            for st in self.stats.values():
                st.update(win_sent=0, win_filtered=0, win_fetches=0, win_failures=0)
            self.window_start = time.time()
        # if delivery failed, the counters keep accumulating into the next summary

    # ---- main loop ----

    def run(self):
        feeds = self.cfg["feeds"]
        poll = self.s["poll_interval_seconds"]
        jitter = self.s["jitter_seconds"]
        flush_every = self.s["state_flush_minutes"] * 60

        t = time.monotonic()
        due = {f["id"]: t + 5 * i for i, f in enumerate(feeds)}     # stagger the first round
        next_flush = t + flush_every
        next_summary = self.next_summary_after(dt.datetime.now(self.tz))
        if next_summary:
            log.info("First summary at %s", next_summary.strftime("%Y-%m-%d %H:%M %Z"))

        while not self.stop.is_set():
            for f in feeds:
                if self.stop.is_set():
                    break
                if due[f["id"]] <= time.monotonic():
                    self.process_feed(f)
                    interval = f.get("interval_seconds", poll)
                    due[f["id"]] = time.monotonic() + interval + random.uniform(0, jitter)

            if time.monotonic() >= next_flush:
                if self.state.dirty:
                    self.state.save(clean=False)
                next_flush = time.monotonic() + flush_every

            if next_summary and dt.datetime.now(self.tz) >= next_summary:
                self.send_summary(next_summary)
                next_summary = self.next_summary_after(dt.datetime.now(self.tz))

            wait = min(min(due.values()), next_flush) - time.monotonic()
            self.stop.wait(max(1.0, min(30.0, wait)))


# --------------------------------------------------------------------------
# Helper modes
# --------------------------------------------------------------------------

def run_check(cfg):
    http = requests.Session()
    http.headers["User-Agent"] = cfg["s"]["user_agent"]
    bad = 0
    for f in cfg["feeds"]:
        try:
            entries, _, _ = fetch_feed(http, f["url"], cfg["s"]["request_timeout_seconds"])
            title = " ".join((entries[0].get("title") or "").split())
            print(f"OK    {f['name']}: {len(entries)} items, newest: {title[:70]}")
        except Exception as e:
            bad += 1
            print(f"FAIL  {f['name']}: {type(e).__name__}: {e}")
    sys.exit(1 if bad else 0)


def run_find_ids(cfg):
    tg = Telegram(cfg["token"], cfg["s"]["request_timeout_seconds"])
    try:
        updates = tg.call("getUpdates", timeout=0) or []
    except TelegramError as e:
        sys.exit(f"getUpdates failed: {e}")
    chats = {}
    for u in updates:
        for kind in ("message", "channel_post", "edited_channel_post", "my_chat_member"):
            chat = (u.get(kind) or {}).get("chat")
            if chat:
                chats[chat["id"]] = chat
    if not chats:
        print("No chats found. Send the bot a message (or post in the channel where the bot is admin), "
              "then run this again.")
        return
    for cid, chat in chats.items():
        name = chat.get("title") or chat.get("username") or chat.get("first_name") or "?"
        print(f"{cid:>16}   {chat.get('type'):<8}  {name}")


def run_test_admin(cfg):
    if not cfg["admin_chat_id"]:
        sys.exit("admin_chat_id is not set in the config (0 = disabled)")
    tg = Telegram(cfg["token"], cfg["s"]["request_timeout_seconds"])
    try:
        tg.send(cfg["admin_chat_id"], "rss2telegram: test message. Summaries and alerts will arrive here.")
        print("Test message sent.")
    except TelegramError as e:
        sys.exit(f"Sending failed: {e}")


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="Forward new RSS items to Telegram channels.")
    ap.add_argument("--config", default=os.environ.get("RSS2TG_CONFIG", DEFAULT_CONFIG))
    ap.add_argument("--check", action="store_true", help="fetch each feed once and report")
    ap.add_argument("--find-ids", action="store_true", help="list chat IDs the bot has seen")
    ap.add_argument("--test-admin", action="store_true", help="send a test message to admin_chat_id")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stdout)
    cfg = load_config(args.config)

    if args.check:
        run_check(cfg)
    if args.find_ids:
        run_find_ids(cfg)
        return
    if args.test_admin:
        run_test_admin(cfg)
        return

    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())

    state = State(cfg["s"]["state_file"])
    state.load()
    known = {f["id"] for f in cfg["feeds"]}
    for fid in list(state.data["feeds"]):
        if fid not in known:
            del state.data["feeds"][fid]        # feed removed from config

    tg = Telegram(cfg["token"], cfg["s"]["request_timeout_seconds"])
    fwd = Forwarder(cfg, state, tg, stop)

    if state.status in ("unclean", "corrupt"):
        fwd.force_baseline = set(known)
        note = "UNCLEAN shutdown detected: all feeds baselined, items from downtime skipped."
    elif state.status == "first":
        note = "first run: all feeds will be baselined (nothing old is sent)."
    else:
        note = "clean restart: continuing where I left off."
    log.info("Starting (%s): %s", state.status, note)

    state.save(clean=False)     # from now on, a missing clean=true means we died uncleanly
    fwd.notify_admin(f"rss2telegram started - {note}")

    try:
        fwd.run()
    finally:
        state.save(clean=True)  # runs on SIGTERM and on Python exceptions; not on power loss / kill -9
        log.info("State saved, stopped.")


if __name__ == "__main__":
    main()
