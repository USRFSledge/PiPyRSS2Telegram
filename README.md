# rss2telegram

Forwards new items from RSS feeds to Telegram channels. One small Python program that runs as a background service on a Raspberry Pi (or any Debian-like system). It keeps its state in memory and writes it to disk only occasionally, to spare the drive.

This document has three parts:

1. [Part 1: Installation](#part-1-installation): set it up from scratch.
2. [Part 2: User manual](#part-2-user-manual): configure it, use it, read its messages, fix problems.
3. [Part 3: Developer manual](#part-3-developer-manual): how it works inside, and how to change it.

Files in this package:

| File | Goes to |
|---|---|
| `rss2telegram.py` | `/opt/rss2telegram/` |
| `config.example.toml` | `/opt/rss2telegram/config.toml` (after editing) |
| `rss2telegram.service` | `/etc/systemd/system/` |
| state file (created automatically) | `/var/lib/rss2telegram/state.json` |

---

# Part 1: Installation

Tested design target: Raspberry Pi 4, DietPi (Debian 13 "trixie"), Python 3.13. Any system with Python 3.11 or newer and systemd works.

## 1.1 Install dependencies

```bash
sudo apt install python3-feedparser python3-requests
python3 -c "import feedparser, requests; print('ok', feedparser.__version__)"
```

If the last line prints an error instead of `ok`, stop and fix that first (see Troubleshooting in Part 2).

## 1.2 Create the service user and folders

```bash
sudo useradd --system --home-dir /opt/rss2telegram --shell /usr/sbin/nologin rss2telegram
sudo mkdir -p /opt/rss2telegram
sudo cp rss2telegram.py /opt/rss2telegram/
sudo cp config.example.toml /opt/rss2telegram/config.toml
sudo chmod 755 /opt/rss2telegram/rss2telegram.py
sudo chown root:rss2telegram /opt/rss2telegram/config.toml
sudo chmod 640 /opt/rss2telegram/config.toml      # contains the bot token: not world-readable
```

## 1.3 Telegram setup

1. In Telegram, talk to **@BotFather**, send `/newbot`, and note the token.
2. Create your channels. Add the bot to each as an **administrator** with permission to post messages.
3. Send your new bot a message (any text) from your own account, and post one message in each channel.
4. Put the token in the config, then list the IDs the bot has seen:

```bash
sudo nano /opt/rss2telegram/config.toml
sudo -u rss2telegram python3 /opt/rss2telegram/rss2telegram.py --find-ids
```

The output looks like `-1001234567890   channel   My Channel` and `123456789   private   Your Name`.
Use the negative numbers as `chat_id` for channels (or `"@name"` for public ones), and the positive private-chat number as `admin_chat_id`.
`--find-ids` only shows activity from roughly the last 24 hours, so post first, then run it. If your private chat does not show up, send the bot a message that @mentions it (bots have "privacy mode" on by default).

Then check that your private chat works:

```bash
sudo -u rss2telegram python3 /opt/rss2telegram/rss2telegram.py --test-admin
```

## 1.4 Test the feeds (nothing is sent)

```bash
sudo -u rss2telegram python3 /opt/rss2telegram/rss2telegram.py --check
```

Every feed should say `OK` with an item count. A feed that says `FAIL` is skipped at runtime without disturbing the others; the reason is printed.

## 1.5 Start the service

```bash
sudo cp rss2telegram.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now rss2telegram
sudo systemctl status rss2telegram
sudo journalctl -u rss2telegram -f     # live log (Ctrl+C to leave); sudo is needed on DietPi
```

On the first run every feed is **baselined**: current items are marked as seen and nothing is posted. From then on, only new items are sent. You get a silent start-up note in your private chat.

---

# Part 2: User manual

## 2.1 What it does

Every few minutes it checks each configured RSS feed. For every item it has not seen before, it posts one message (title and link) to the Telegram channel(s) you linked to that feed. Telegram turns the link into a preview card.

- One **bot** posts to all your channels.
- Each **feed** can go to one or more channels; each **channel** can receive several feeds.
- Settings live in one text file, `config.toml`. There is no web interface; you read the log and your private Telegram chat instead.
- It sends **title and link only**. No images, no summaries of the article text.

What a message looks like (the tag is optional, see 2.4):

```
#hvzeeland Brand in woning aan de Voorstraat
https://www.hvzeeland.nl/nieuws/...
```

## 2.2 Everyday use: cheat sheet

You normally do nothing. These are the commands you may need:

| I want to... | Command |
|---|---|
| See whether it runs | `sudo systemctl status rss2telegram` |
| Watch the log live | `sudo journalctl -u rss2telegram -f` |
| Read today's log | `sudo journalctl -u rss2telegram --since today` |
| Read the last 100 lines | `sudo journalctl -u rss2telegram -n 100 --no-pager` |
| Edit the settings | `sudo nano /opt/rss2telegram/config.toml` |
| Apply edited settings | `sudo systemctl restart rss2telegram` |
| Stop / start it | `sudo systemctl stop rss2telegram` / `sudo systemctl start rss2telegram` |
| Test all feeds once, sending nothing | `sudo -u rss2telegram python3 /opt/rss2telegram/rss2telegram.py --check` |
| Send a test message to myself | `sudo -u rss2telegram python3 /opt/rss2telegram/rss2telegram.py --test-admin` |
| List chat IDs the bot has seen | `sudo -u rss2telegram python3 /opt/rss2telegram/rss2telegram.py --find-ids` |

On DietPi the system log is kept in RAM: it is gone after a reboot. That is intended (fewer disk writes). Your private Telegram chat with the bot is the long-term record.

### Start, stop, restart and autostart

The news forwarder runs as the systemd service `rss2telegram`. **It starts by itself when the Pi boots**, as long as it is "enabled", which the installation did (`systemctl enable --now`). If it crashes, systemd restarts it after 30 seconds. It does not restart after you stopped it yourself.

| I want to... | Command |
|---|---|
| Start it | `sudo systemctl start rss2telegram` |
| Stop it | `sudo systemctl stop rss2telegram` |
| Restart it (after editing the config) | `sudo systemctl restart rss2telegram` |
| See whether it runs | `sudo systemctl status rss2telegram` (or `sudo systemctl is-active rss2telegram`, which prints `active`) |
| Check that it starts at boot | `sudo systemctl is-enabled rss2telegram` (prints `enabled`) |
| Stop it from starting at boot | `sudo systemctl disable rss2telegram` (it keeps running until stopped) |
| Start at boot again | `sudo systemctl enable rss2telegram` |
| Turn off now and for every boot | `sudo systemctl disable --now rss2telegram` |
| Turn on now and for every boot | `sudo systemctl enable --now rss2telegram` |

What happens around a reboot:

- `sudo reboot` or `sudo shutdown`: systemd stops the service cleanly first (the state is saved with `clean=true`). After the boot it starts again on its own, and sends anything that was published meanwhile.
- A power cut: it also starts again by itself, but the previous shutdown was unclean, so everything currently in the feeds is skipped silently to avoid duplicates (see 2.3). You get a note in your private chat.
- Every start staggers the first fetch of the feeds by a few seconds each, so it takes about a minute before all feeds have been checked once.
- While it is stopped, nothing is posted. When it starts again after a clean stop, it catches up (up to 30 items per feed, see 2.3).

## 2.3 Restarts, power cuts and what to expect

The program keeps its list of "already sent" items in memory and writes it to `/var/lib/rss2telegram/state.json` every 30 minutes (only if something changed) and when it is stopped properly.

| Situation | What happens next |
|---|---|
| `systemctl restart/stop`, reboot, or a program crash | Clean: state is saved. On the next start it continues where it left off and **sends anything published in the meantime**. |
| Power cut or hard kill | Unclean: the saved state may be up to 30 minutes old. To avoid posting duplicates, it **silently marks everything currently in the feeds as seen**. Articles published while it was down are skipped. You get a note in your private chat. |
| First start, or a feed you just added | The feed's current items are marked as seen, nothing is sent. Only later articles are posted. |
| Down for a long time, then clean start | At most 30 new items per feed are sent (`max_new_per_run`); older ones are marked seen without sending. This also protects a channel if a website suddenly changes all its article IDs. |

The state file is a convenience, not precious data. If you delete it, the next start behaves like a first start.

## 2.4 The configuration file

`/opt/rss2telegram/config.toml` has four kinds of sections. After any edit, run `sudo systemctl restart rss2telegram`.

### `[telegram]`

| Key | Meaning |
|---|---|
| `bot_token` | Token from @BotFather. Keep it secret. |
| `admin_chat_id` | Your private chat with the bot (a positive number). Summaries and alerts go here. `0` switches them off. |

### `[settings]` (all optional)

| Key | Default | Meaning |
|---|---|---|
| `poll_interval_seconds` | `300` | How often each feed is checked. |
| `jitter_seconds` | `30` | Random extra delay, so sites are not hit at exactly the same moment every time. |
| `state_flush_minutes` | `30` | Maximum time between state writes to disk (only if something changed). |
| `request_timeout_seconds` | `20` | Give up on a slow website or Telegram call after this long. |
| `send_delay_seconds` | `3.5` | Pause between Telegram messages (Telegram allows about 20 per minute per channel). |
| `max_new_per_run` | `30` | Safety valve: more new items than this at once are not all sent, see 2.3. |
| `user_agent` | `rss2telegram/1.0 (...)` | How the program introduces itself to websites. |
| `state_file` | `/var/lib/rss2telegram/state.json` | Where the state is saved. The service user must be allowed to write there. |
| `timezone` | `Europe/Amsterdam` | Used for the summary times. |
| `summary_times` | `["07:30", "12:30", "17:30", "22:00"]` | Local times of the summaries. `[]` = none. |
| `alert_after_failures` | `3` | Failed rounds in a row before an alert is sent. |

### `[channels.NAME]`

One section per Telegram channel. `NAME` is a label of your choice that feeds refer to.

```toml
[channels.hulpdiensten]
chat_id = -1001234567890        # numeric id, no quotes
# or, for a public channel:
# chat_id = "@mychannelname"    # with quotes
```

The bot must be an **administrator** of the channel with permission to post.

### `[[feeds]]`

One block per feed (note the double brackets).

| Key | Required | Meaning |
|---|---|---|
| `id` | yes | Short unique label without spaces. It is the key in the state file. |
| `name` | yes | Display name used in the log, summaries and alerts. |
| `url` | yes | The RSS/Atom feed address. |
| `channels` | yes | List of channel names, e.g. `["nu"]` or `["a", "b"]`. |
| `tag` | no | Short text in front of every title, e.g. `"#hvzeeland"`. Useful when several feeds share a channel. |
| `interval_seconds` | no | Check this feed at this interval instead of `poll_interval_seconds`. |
| `send_existing` | no | `true` or a number. On the feed's very first fetch, post what is in the feed right now instead of staying silent: `true` = everything, `10` = only the newest 10. Only acts once per feed (see 2.5). |
| `exclude` | no | List of words. An item is skipped if any word occurs in its title or categories. |
| `include` | no | List of words. Only items with at least one of the words in title or categories are sent. |

Word matching is case-insensitive and matches parts of words (`"sport"` also matches "Sportnieuws"). Skipped items are remembered and never come back.

### TOML tips

- Text goes in double quotes, numbers do not. Channel IDs like `-1001234567890` are numbers; `@name` is text.
- Lists use square brackets with commas: `["a", "b"]`.
- A line starting with `#` is a comment. Delete the `#` to activate an example line.
- If the file has a mistake, the service refuses to start and logs a line starting with `Config error:` (and systemd retries every 30 seconds). Fix the file, then restart.

## 2.5 Common tasks

**Add a feed to an existing channel**
Add a `[[feeds]]` block with `channels = ["existing_channel_name"]`, optionally a `tag`. Restart. The feed is baselined, so no old articles are posted.

**Add a feed and post what is in it right now**
Normally a new feed is baselined, so only later articles are posted. Add `send_existing = true` (everything currently in the feed) or `send_existing = 10` (only the newest 10) to the feed block, and restart. It acts once, on the feed's first fetch; afterwards the feed behaves normally. Notes: the 30-item safety valve does not apply to this first send; a big feed takes a while (about 3.5 seconds per message), during which the other feeds wait; and the option is ignored after a power cut or hard kill, because avoiding duplicates comes first. If the state file is ever deleted, a feed that still has `send_existing` will post its existing items again, so remove the line once it has done its job. Try it on a test channel first.

**Add a new channel**
Create the channel in Telegram, add the bot as administrator, find its ID with `--find-ids` (post a message in the channel first), add a `[channels.NAME]` section, and point feeds at it.

**Send one feed to two channels**
`channels = ["a", "b"]`.

**Quieten a noisy feed (for example NU.nl sport)**
Either add `exclude = ["sport", "voetbal"]` to the feed, or use a section feed such as `https://www.nu.nl/rss/Algemeen` instead of the full feed. Check what a feed's categories look like by looking at its XML in a browser.

**Change when summaries arrive, or switch them off**
`summary_times = ["08:00", "20:00"]` in `[settings]`, or `summary_times = []`. To switch off alerts and summaries together, set `admin_chat_id = 0`.

**Check a feed less often**
`interval_seconds = 1800` in that feed's block.

**Pause it for a while**
`sudo systemctl stop rss2telegram`. When started again (a clean start), it catches up on what was published in the meantime, within the 30-per-feed limit.

**Remove a feed**
Delete its `[[feeds]]` block and restart. Its remembered items are dropped from the state at that start.

**Rename a feed's `id`**
The program sees this as a different, new feed: it is baselined (so nothing is flooded), and the old one is dropped. It is safe but resets that feed's memory.

**Change the bot token**
Replace `bot_token`, restart. State and channels are unaffected.

## 2.6 Summaries and alerts

Both arrive in your private chat with the bot (when `admin_chat_id` is set).

**Summary** (silent, no sound) at the configured times. Example:

```
📰 rss2telegram summary 12:30
covers the last 4h 59m

NU.nl: 21 sent, 12 filtered
Tweakers: 4 sent
PZC Vlissingen: 3 sent
HVZeeland: 5 sent
112 Vlissingen-Souburg: 0 sent
ZeelandVeilig: 0 sent
⚠️ Veiligheidsregio Zeeland: 0 sent, 3 errors in 10 rounds
   still failing: HTTPError: 404 Client Error: Not Found for url: ...

Total sent: 33
Up for 3d 4h; tracking 4210 items (state file 412 KB)
```

- `sent`: messages delivered to Telegram in that period. `filtered`: items skipped by an include/exclude rule.
- `errors in N rounds`: problems while fetching the feed or posting to Telegram.
- The ⚠️ line means the feed is failing **right now** (the latest round also failed). The line below shows the last error.
- A summary is sent even if nothing happened: zero from a busy feed is useful information.
- If a summary cannot be delivered, its numbers are included in the next one.

**Alert** (with sound) when a feed has failed `alert_after_failures` rounds in a row. You get one alert per outage and one "working again" message when it recovers. With the default 5-minute interval that is roughly 15 minutes of trouble before you hear about it; feeds with `interval_seconds = 1800` take longer.

**A dead Pi cannot report itself.** If a summary you expect does not arrive, the Pi, its network or the service is down. The missing message is the alarm.

## 2.7 Reading the log

| Log line | Meaning |
|---|---|
| `Starting (clean): ...` / `(first)` / `(unclean)` / `(corrupt)` | How the previous run ended, and what the program will do about it (see 2.3). |
| `First summary at 2026-12-12 07:30 CET` | Scheduled time of the next summary. |
| `NU.nl: baselined 96 items (nothing sent)` | The feed's current items were recorded without posting. Normal on first start. |
| `NU.nl: sent: <title>` | One article posted. |
| `NU.nl: sent (after earlier failure): <title>` | An article that failed to post earlier, now delivered by the retry. |
| `NU.nl: failure #1 in a row: ... (while sending: <title> -> channel 'nu')` | A fetch or post failed; for a failed post the title and channel are named. Logged at failures 1, 12, 24, ... to keep the log short. |
| `X: 45 new items at once; marked 15 older ones as seen without sending` | The 30-per-run safety valve fired. |
| `Telegram rate limit, waiting 12s` | Telegram asked it to slow down; it waits and retries once. |
| `X: item without link skipped: ...` | A feed item had no link; it cannot be posted. |
| `Could not notify admin: ...` | A summary, alert or start-up note to your private chat failed. |
| `State file unreadable (...); starting fresh` | The state file was damaged; treated like an unclean start. |
| `State saved, stopped.` | Clean shutdown completed. |

## 2.8 Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| `import feedparser` fails | `sudo apt install python3-feedparser python3-requests`. If it still fails with a Python-version error, tell the developer: the apt package may be too old for your Python. |
| Service will not start; log shows `Config error: ...` | The message names the problem (missing key, unknown channel, bad timezone, bad time format). Fix `config.toml`, then `sudo systemctl restart rss2telegram`. |
| `Cannot read config ... Permission denied` | The service user cannot read the file. `sudo chown root:rss2telegram /opt/rss2telegram/config.toml; sudo chmod 640 /opt/rss2telegram/config.toml` |
| `HTTP 401 Unauthorized` | Wrong bot token. |
| `HTTP 400 ... chat not found` | Wrong `chat_id`, or the bot was never added to that channel. Public channels: use `"@name"` including the quotes. |
| `HTTP 403 ... not enough rights / bot is not a member` | The bot is not an administrator of the channel, or lacks permission to post messages. |
| `--find-ids` shows nothing | Post a message in the channel (bot must be admin) and message the bot privately (use an @mention in groups), then run it again within 24 hours. |
| First start posted nothing | Correct: the first start only records existing items. New articles are posted from then on. |
| Nothing posted for hours | Check `sudo journalctl -u rss2telegram -n 100`. Look for `failure` lines, and check the summary. Some feeds are simply quiet. |
| A feed shows `FAIL` in `--check` with HTTP 403 or 429 | The website refuses the request. Try another `user_agent` in `[settings]`, a longer `interval_seconds`, or find another feed URL. |
| A feed fails with "no items found in feed" | The URL no longer returns a valid feed (maybe an error page or a login wall). Open the URL in a browser. |
| Duplicate posts | Usually two different feeds covering the same event (different titles and links; this is not detected). If one feed posts the same article repeatedly, the site probably changes its article IDs: check with `--check` and tell the developer. |
| A flood of old articles | Should not happen (baseline, 30-item cap). If it does: stop the service and ask the developer, with the log. |
| Summaries at the wrong time | Check `timezone` in `[settings]` (default `Europe/Amsterdam`). |
| No summaries or alerts | `admin_chat_id` is `0`, or you never pressed Start in the chat with the bot. Test with `--test-admin`. |
| Service keeps restarting | `sudo journalctl -u rss2telegram -n 50`: the last lines before each restart show why. |
| `journalctl` says no journal files were opened | Use `sudo journalctl ...` (or add your user to the `systemd-journal` group). |
| Telegram previews are empty for one site | The site blocks link previews or sits behind a paywall (PZC may show only a teaser). Nothing to fix on this side. |

## 2.9 Maintenance

**Update the program** (new `rss2telegram.py`):

```bash
sudo cp rss2telegram.py /opt/rss2telegram/
sudo systemctl restart rss2telegram
```

Your `config.toml` keeps working; new settings are optional. A normal restart is a clean one, so nothing published in the meantime is missed.

**Backup:** only `config.toml` really matters. The state file is optional: without it the program simply baselines again.

**Uninstall:**

```bash
sudo systemctl disable --now rss2telegram
sudo rm /etc/systemd/system/rss2telegram.service
sudo systemctl daemon-reload
sudo rm -r /opt/rss2telegram /var/lib/rss2telegram
sudo userdel rss2telegram
```

## 2.10 Good to know

- Works from **feeds** only. Sites without a feed would need a separate scraping step (not built in).
- Two feeds that cover the same incident produce two messages; there is no cross-feed duplicate detection.
- Each message is a plain-text title plus the link. The tag is plain text, not formatted.
- Telegram limits channel posts to about 20 per minute; with the default pause of 3.5 seconds you stay below that.
- Items are sent oldest first, based on the order inside the feed (newest first is assumed). Publication dates are never used, because two of the feeds have broken dates.

---

# Part 3: Developer manual

For someone who wants to understand, debug or change the code. The program is one file, `rss2telegram.py`, about 650 lines, Python 3.11+, with `feedparser` and `requests` as the only dependencies.

## 3.1 Design decisions and why

| Decision | Reason |
|---|---|
| One long-running process, state in memory | Minimal disk writes on an SSD-as-OS Pi; no state reload per run. |
| State flushed every N minutes, only if changed, plus on clean shutdown | Wear and tear is negligible (a few KB to 1 MB per flush). |
| A `clean` flag in the state file | A power cut leaves stale state, which would cause duplicate posts. The flag lets the next start detect that and baseline silently instead. |
| "Mark as read" on baseline | Chosen trade-off: after a power cut, skip downtime items rather than risk duplicates. |
| Key items on GUID, fall back to link, then title | GUIDs are stable on the target feeds. Dates are never used (two feeds have broken `pubDate`). |
| Mark an item seen only after Telegram accepted it | A failed send is retried next round, never lost. |
| Per-channel delivery tracking in memory | A retry after a partial failure must not double-post to the channel that already got it. |
| Prune only when old AND no longer listed | Some feeds list items back to 2018; pruning by age alone would re-post them. |
| Empty feed counts as failure | An error page parsed as an empty feed must not trigger pruning or "everything vanished". |
| Plain text messages, no `parse_mode` | No escaping bugs, no markup injection from feed titles. |
| `requests` fetches, `feedparser` only parses | Timeouts and conditional GET (ETag/Last-Modified) are under our control. |
| Single thread | Simplicity; the workload is a few HTTP requests every few minutes. No locks needed. |
| No Docker, no database server | Few dependencies; systemd already provides restart, logging and sandboxing. |

## 3.2 Architecture

```
                    config.toml
                         |
                    load_config()
                         |
 main() ---> State.load() ---> decide baseline mode ---> State.save(clean=False)
                                      |
                              Forwarder.run()  (loop, one thread)
                                      |
         +----------------------------+------------------------------+
         |                            |                              |
   due feeds?                  flush due?                     summary due?
         |                            |                              |
 process_feed(feed)           State.save(clean=False)        send_summary()
         |                      (only if dirty)                      |
   fetch_feed() --- requests.get (ETag) --- feedparser.parse   build_summary()
         |                                                           |
   304 / baseline / new items                                  notify_admin()
         |
   passes_filter() -> deliver() -> Forwarder.send() -> Telegram.send()
         |
   round_ok() / record_failure()  ->  alerts via notify_admin()

 SIGTERM/SIGINT -> stop Event set -> loop ends -> State.save(clean=True)
```

## 3.3 Code map

| Name | Responsibility |
|---|---|
| `DEFAULTS`, `PRUNE_AFTER_DAYS`, `TELEGRAM_API` | Settings defaults and constants. `TELEGRAM_API` is patchable for tests. |
| `load_config(path)` | Reads TOML, validates (exits with a clear `Config error:` message), builds the `cfg` dict: `token`, `admin_chat_id`, `s` (settings), `tz`, `summary_times`, `channels`, `feeds`. |
| `TelegramError`, `Telegram` | Thin Bot API client. `call()` turns every failure into `TelegramError` (with `retry_after` if Telegram sent one). `send()` posts a message, link preview on. |
| `State` | In-memory state, `load()`, atomic `save(clean)`, `feed(id)` accessor, `dirty` flag, `status` (`first`, `clean`, `unclean`, `corrupt`). |
| `fetch_feed(...)` | Conditional GET, returns `(entries, etag, modified)`; `entries` is `None` on HTTP 304. Raises on HTTP errors and on empty feeds. |
| `entry_key(entry)` | Identity of an item: `id`, else `link`, else `title`. |
| `new_stats()`, `passes_filter()`, `fmt_duration()` | Per-feed counters; include/exclude test; "4h 59m" formatting. |
| `Forwarder` | The core. See below. |
| `run_check`, `run_find_ids`, `run_test_admin` | Helper modes that do not touch state. |
| `main()` | Argument parsing, startup sequence, signal handlers, final save. |

`Forwarder` methods:

| Method | Responsibility |
|---|---|
| `send` | `Telegram.send` plus one retry after a Telegram rate limit (`retry_after` up to 60 s). |
| `notify_admin` | Message to the admin chat; returns True if delivered. Never raises. |
| `record_failure` / `round_ok` | Failure counting, alert after the threshold, recovery message. |
| `process_feed` | One round for one feed (details in 3.5). |
| `deliver` | Posts one item to all channels of its feed and marks it seen. |
| `prune` | Removes old unlisted items from `seen`. |
| `next_summary_after`, `build_summary`, `send_summary` | Summary scheduling and content. |
| `run` | The main loop. |

## 3.4 Data structures

**State file** (`state.json`, `STATE_VERSION = 1`):

```json
{
  "version": 1,
  "clean": true,
  "saved_at": 1797000000,
  "feeds": {
    "hvz": {
      "seen": { "https://www.hvzeeland.nl/nieuws/123": 1797000000 },
      "etag": "\"abc123\"",
      "modified": "Fri, 11 Dec 2026 12:00:00 GMT",
      "baselined": true
    }
  }
}
```

`seen` maps item key to "last time this item was listed in the feed" (Unix time). That timestamp is what the pruning rule uses.

**Per-feed stats** (memory only, lost on restart, by design):
`consecutive_failures`, `last_ok`, `last_error`, `alerted`, and the summary-window counters `win_sent`, `win_filtered`, `win_fetches`, `win_failures`.

**Forwarder memory-only fields:** `force_baseline` (feed ids), `delivered` (`(feed_id, key)` to set of channel names for partially delivered items), `window_start`, `started`.

## 3.5 Key algorithms and invariants

### Startup and the clean flag

1. `State.load()` sets `status`.
2. Feeds in the state but not in the config are dropped.
3. `unclean` or `corrupt`: `force_baseline` is set for all feeds. `first`: new feeds are not yet `baselined`, so they baseline naturally. `clean`: continue normally.
4. `State.save(clean=False)` immediately. From this moment, a missing `clean=true` means "we died uncleanly".
5. Admin note, then `run()`.
6. `finally:` `State.save(clean=True)`. This covers SIGTERM, SIGINT and Python exceptions. It does not cover power loss or `kill -9`, which is exactly the case the flag detects.

### `process_feed` in order

1. `fetch_feed` with stored ETag/Last-Modified. Exception: `record_failure`, return.
2. Store the new ETag/Last-Modified. HTTP 304: `round_ok`, return.
3. Build `(key, entry)` list; refresh the timestamp of items that are already known (this protects listed items from pruning).
4. If the feed has `send_existing` and has never been fetched (and is not in `force_baseline`): set `baselined`, keep all new items (or only the newest N when `send_existing` is a number, marking the rest seen), and continue with step 5 with the safety valve disabled for this round.
   Otherwise, if the feed is not yet baselined, or in `force_baseline`: mark all new items seen, **send nothing**, prune, `round_ok`, return.
5. Reverse the new items (feeds list newest first, we post oldest first). If more than `max_new_per_run`: mark the oldest excess as seen without sending.
6. For each item: skip duplicates within the feed, apply `passes_filter` (filtered items are marked seen), then `deliver`. On a delivery failure: clear the stored ETag/Last-Modified (otherwise the next fetch returns 304 and the retry never happens), stop processing this feed, and do not call `round_ok`.
7. `prune`. `round_ok` only if no delivery failed.

### Delivery

`deliver` builds `"{tag} {title}\n{link}"` (no tag: just title and link). For each channel not yet in `delivered[(feed, key)]`: send, remember the channel, wait `send_delay_seconds`. Only after all channels succeeded is the item marked seen. A failure on channel B after success on A leaves A in `delivered`, so the retry goes to B only. This tracking is in memory only (see 3.9).

### Pruning

After the refresh in `process_feed`, any `seen` entry with a timestamp older than `PRUNE_AFTER_DAYS` (90) is by definition not listed in the current feed. Pruning runs only after a successful, non-empty fetch (a 304 returns early, and an empty feed raises before this point). A feed failing for months therefore never prunes anything.

### Dirty flag

`State.dirty` is set when `seen` gains or loses entries or baselining happens. It is **not** set by timestamp refreshes or by ETag changes, so a quiet feed does not cause disk writes. The periodic flush writes only if `dirty`. The shutdown save always writes (it must set `clean=true`), so refreshed timestamps and ETags are persisted then.

### Failure and alert state machine

- `consecutive_failures` increments in `record_failure` (fetch errors, empty feeds, Telegram send errors) and resets only in `round_ok`, which is reached only when both the fetch and all deliveries of that round succeeded. (Resetting on fetch success alone would let a persistent Telegram error flap between 0 and 1 and never alert.)
- When `consecutive_failures >= alert_after_failures` and `alerted` is False: send an alert; set `alerted = True` only if the alert was delivered (otherwise retry on the next failure).
- `round_ok` with `alerted == True`: send "working again", clear `alerted`.

### Summary scheduling

`next_summary_after(now)` returns the first configured local time strictly after `now`, today or the next day(s), as a timezone-aware datetime (so DST changes are handled by `zoneinfo`). The loop compares `datetime.now(tz)` with it every wake-up (at most 30 s apart), sends, and recomputes. `send_summary` resets the window counters and `window_start` only if delivery succeeded, so a failed summary rolls into the next one. A summary time that passes while the process is down is simply skipped.

### Loop timing

Each feed has a `due` time (monotonic clock). After processing: `now + interval + random(0, jitter)`. The first round is staggered by 5 seconds per feed. The loop sleeps with `stop.wait(...)`, at most 30 seconds, so a stop signal ends the wait immediately.

## 3.6 Threading, errors and shutdown

- One thread, no locks. `threading.Event` (`stop`) is set by the SIGTERM/SIGINT handlers; every sleep is `stop.wait`.
- Every network call has a timeout. `process_feed` catches `Exception` around the fetch, so one broken feed cannot stop the others. Telegram errors are `TelegramError`.
- Worst case for shutdown: an in-flight HTTP request finishes (at most `request_timeout_seconds`). The unit file allows 30 s (`TimeoutStopSec`).
- Unexpected exceptions escape `run()`, the `finally` block saves state, the process exits non-zero, and systemd restarts it after 30 s (`Restart=always`).

## 3.7 Security notes

- **Bot token:** never log or format a `requests` exception in the Telegram client: its text contains the request URL, which contains the token. `Telegram.call` reports only the exception type. Keep it that way when changing that code.
- **Config permissions:** `root:rss2telegram`, mode 640.
- **systemd sandbox:** dedicated user, `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`, `PrivateDevices`, a `MemoryMax` cap; only `/var/lib/rss2telegram` is writable (via `StateDirectory`).
- **Trust boundary:** feed content is untrusted. Titles are sent as plain text, so there is no markup injection. Links are posted as given: a compromised feed could make your channel post a malicious link. Only add sources you trust.

## 3.8 Extending the program

**Add a setting.** Add it to `DEFAULTS`, validate it in `load_config`, use it via `self.s[...]`, document it in the table in 2.4 and in `config.example.toml`.

**Add a per-feed option.** Read it with `feed.get("name", default)` where the feed is processed, validate it in the `load_config` feed loop, document it in 2.4. `tag`, `interval_seconds`, `include`/`exclude` are examples.

**Change the message format.** Only `deliver` builds the text. For formatting (bold, links), add `parse_mode` to `Telegram.send` and escape titles properly.

**Support a source without a feed.** `process_feed` needs a list of entries where each supports `.get("id")`, `.get("link")`, `.get("title")` and optionally `.get("tags")` (a list of dicts with `"term"`). Write a function with the same return contract as `fetch_feed` that scrapes a page into such dicts, and select it per feed with a new config key (for example `type = "scrape"`). Order the entries newest first.

**Add bot commands** (for example `/status`). The loop currently never reads from Telegram. Add a `getUpdates` call with a short timeout to the loop (offset handling needed), accept commands only from `admin_chat_id`, and reuse `build_summary` for `/status`.

**Add another alert type.** Use `notify_admin(text, silent=False)`; keep a flag in the stats dict to avoid repeating the alert, as `alerted` does.

**Change the state format.** Bump `STATE_VERSION`. `State.load` then treats old files as `corrupt` (fresh start with baseline), which is safe. Add a migration only if keeping history matters.

## 3.9 Known limitations

- **Partial delivery is memory-only.** If an item reached channel A but not B and the process restarts before the retry, the item is re-sent to both.
- **No cross-feed duplicate detection** (HVZeeland and 112Vlissingen often cover the same incident).
- **Order assumption:** feeds list newest first. If a feed does the opposite, posts arrive newest first.
- **Items beyond `max_new_per_run` are dropped** (marked seen, not sent).
- **Missed summaries are not repeated** after downtime.
- **GUID instability** on a source leads to repeat posts (bounded by the 30-per-run cap). Switch that feed's identity to the link, or find a better feed.
- **No metrics history:** stats are per run, in memory.

## 3.10 Testing and debugging

**Never run a second instance against the production state and channels while the service runs.** Two processes would both post, and overwrite each other's state. Stop the service first, or use a separate config with a test bot/channel and its own `state_file`.

Start with the built-in modes: `--check` (fetch and parse every feed, nothing sent, no state) and `--test-admin`.

Inspect the state: `sudo python3 -m json.tool /var/lib/rss2telegram/state.json | less`. To simulate a power cut, stop the service, set `"clean": false` in that file, and start it: it should log `Starting (unclean)` and baseline all feeds.

Unit-test style, without any network access to Telegram: serve a feed from a local folder, and use a fake Telegram object with a `send(chat_id, text, silent=False)` method.

```bash
mkdir /tmp/t && cd /tmp/t
# create feed.xml here, then:
python3 -m http.server 8765 &
```

```python
# try.py: run with PYTHONPATH pointing at the folder with rss2telegram.py
import threading, time
from zoneinfo import ZoneInfo
import rss2telegram as r

class FakeTG:
    def __init__(self): self.sent = []
    def send(self, chat_id, text, silent=False): self.sent.append((chat_id, text))

cfg = {"token": "x", "admin_chat_id": None, "tz": ZoneInfo("Europe/Amsterdam"), "summary_times": [],
       "s": {**r.DEFAULTS, "send_delay_seconds": 0, "state_file": "/tmp/t/state.json"},
       "channels": {"a": {"chat_id": "A"}},
       "feeds": [{"id": "f", "name": "F", "url": "http://127.0.0.1:8765/feed.xml",
                  "channels": ["a"], "tag": "#t"}]}
state = r.State(cfg["s"]["state_file"]); state.load()
fw = r.Forwarder(cfg, state, FakeTG(), threading.Event())
feed = cfg["feeds"][0]

fw.process_feed(feed); print(fw.tg.sent)      # first call: baseline, prints []
# now add an <item> at the top of feed.xml, wait 1+ second (Last-Modified has 1 s resolution)
time.sleep(1.2)
fw.process_feed(feed); print(fw.tg.sent)      # prints the new item
```

Useful things to test when changing the code: first-run baseline; no duplicates on repeated rounds; retry after a failed send (make the fake raise `r.TelegramError`); partial failure with two channels; the 30-item cap; pruning of old unlisted versus old listed items; an empty feed; `clean` versus `unclean` startup; alert after N failures and the recovery message; a summary built with `fw.build_summary("12:30")`; `fw.next_summary_after(...)` around midnight and a DST change.

To test the real Telegram client without Telegram, point `r.TELEGRAM_API` at a local HTTP server that answers `{"ok": true, "result": {}}` to POSTs.

## 3.11 Coding conventions

- Keep it a single file with the standard library plus `feedparser` and `requests`; avoid new dependencies.
- Every external call needs a timeout, and failures must be caught close to the call.
- Never log secrets. When in doubt, log the exception type, not its text, on Telegram calls.
- Anything that should survive a restart goes into `State.data`; everything else is deliberately memory-only. Do not add disk writes outside `State.save`.
- Keep log lines sparse: the journal lives in RAM.

## 3.12 Change history

| Version | Changes |
|---|---|
| Stage 1 | Core loop: baseline, dedup, ETag, retry, per-channel delivery, cap, pruning, in-memory state with clean/unclean flag, systemd unit, `--check`, `--find-ids`. Fix during testing: a failed send was never retried because the feed then answered "not modified"; the ETag is now cleared on delivery failure. |
| Stage 2 | Silent scheduled summaries, failure alerts with recovery, include/exclude filter, `--test-admin`. Fix: the failure counter now resets only after a fully successful round, so a persistent Telegram error can reach the alert threshold. |
| Stage 2.1 | Fix: every Telegram call and feed fetch now uses a fresh connection (`Connection: close`). Reused idle keep-alive connections were reset by Telegram or the router, so the first send after a quiet period failed with `network error (ConnectionError)` and was only retried in the next round (about 5 minutes later). |
| Stage 2.2 | Log: a failed post now names the item and channel, and a later successful retry is logged as `sent (after earlier failure)`. |
| Stage 2.3 | New per-feed option `send_existing` (true or a number): post the feed's current items on its first fetch. |
