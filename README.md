# kings-gallery-watcher

Watches **"Queen Elizabeth II: Her Life in Style"** at the King's Gallery
(Royal Collection Trust) for weekday-morning entry slots with 2+ tickets
(February–April 2027) and pushes an instant Telegram alert.

Runs entirely on GitHub Actions — nothing needs to run locally, so it keeps
working while your laptop is asleep.

## How it works

[tickets.rct.uk](https://tickets.rct.uk/product/11/6996) (Tessitura Next) sits
on a **public API gateway**. One timed performance per day; its zones are the
15-minute entry slots of that day, with a live free-seat count:

```
GET  {gw}/api/TXN/Performances?productionSeasonId=99895
GET  {gw}/api/TXN/Performances/ZoneAvailabilities?performanceIds=…&modeOfSaleId=11
POST {gw}/api/Custom/Execute  LWP_PERF_ZONE_AVL(perf_no=…)   # seat statuses
```

Mornings are sold out months ahead ("due to ongoing high demand" — as of Dec
2026 only 15:30–16:15 scraps remain on most days), so what `rct.py` alerts on
is exactly the rare event: a **weekday entry slot between 09:00 and 13:00 with
≥2 seats, in Feb–Apr 2027, confirmed "Available"** by the seat-status proc.

- **Check every 10 minutes** (`rct-watch.yml`, :04/:14/:24/… off the hour),
  **08:00–19:00 UK only** — the cron fires across a UTC band covering both GMT
  and BST, and `rct.py` gates on Europe/London time (DST-safe: BST starts late
  March 2027, mid-window), so no API calls happen at night.
- Each perf+slot is alerted at most once per `alertCooldownH` (config, default
  6h); state in `rct-alerted.json` via the Actions cache. The message also
  lists any non-morning slots free that same day, as a bonus.
- All requirements are knobs in `config-rct.json` (dates, weekday filter, slot
  window, min tickets).
- The daily **heartbeat** (`heartbeat.yml`, 9am UK time) messages the current
  snapshot, warns if `rct-watch` is disabled, and commits a line to
  `STATUS.md` — keeping the repo active so GitHub's 60-day-inactivity rule
  never silently disables the schedules.

## Setup

1. Create the two secrets:

   ```
   gh secret set TELEGRAM_BOT_TOKEN   # paste the bot token from @BotFather
   gh secret set TELEGRAM_CHAT_ID     # your chat id
   ```

2. Test: Actions → **rct-watch** → Run workflow. You should get a Telegram
   message (or nothing, if no slot matches — that's the good "sold out" case).

## Useful commands

```bash
# local dry run (checks live, prints findings, sends nothing)
python3 rct.py --dry-run

# send yourself a test Telegram message
python3 rct.py --test-notify

# daily-style check-in without waiting for 9am
gh workflow run heartbeat.yml -R vega-m/almeida-watcher

# stop / re-arm the watcher
gh workflow disable rct-watch.yml -R vega-m/almeida-watcher
gh workflow enable rct-watch.yml -R vega-m/almeida-watcher

# change dates / slot window / ticket count
$EDITOR config-rct.json
```

## Costs & limits (why this runs forever)

- **Minutes:** the repo is public → GitHub Actions minutes are **unlimited and
  free** on standard runners (the 2,000 min/month free tier applies only to
  private repos). ~66 tiny checks/day, night hours skipped, for £0.
- **Load on RCT's API:** two small GETs per check, human-refresh scale, and
  only 08:00–19:00 UK.
- **60-day scheduler auto-disable:** handled by the heartbeat's daily
  `STATUS.md` commit (keep `heartbeat.yml` enabled!).

## Notes

- When the ping arrives, move fast — a free morning slot disappears as soon as
  someone checks out. Book at
  [tickets.rct.uk/product/11/6996](https://tickets.rct.uk/product/11/6996).
- After you've bought tickets, stop the watcher:
  `gh workflow disable rct-watch.yml -R vega-m/almeida-watcher`
