# almeida-watcher

Two ticket watchers living in one repo, both running on GitHub Actions and
pinging Telegram: nothing needs to run locally, so they keep working while
your laptop is asleep.

1. **watch.yml + watcher.py** — Almeida Theatre **Golden Boy** returns
2. **rct-watch.yml + rct.py** — **King's Gallery (Royal Collection Trust)**,
   "Queen Elizabeth II: Her Life in Style" exhibition: 2 tickets, weekday
   09:00–13:00 entry slots, February–April 2027

## The King's Gallery watcher (rct-watch)

[tickets.rct.uk](https://tickets.rct.uk/product/11/6996) (Tessitura Next) sits
on a **public API gateway**. One timed performance per day; its zones are the
15-minute entry slots of that day, with a live free-seat count:

```
GET  {gw}/api/TXN/Performances?productionSeasonId=99895
GET  {gw}/api/TXN/Performances/ZoneAvailabilities?performanceIds=…&modeOfSaleId=11
POST {gw}/api/Custom/Execute  LWP_PERF_ZONE_AVL(perf_no=…)   # seat statuses
```

Mornings are sold out months ahead ("due to ongoing high demand" — as of Dec
2026 only 15:30–16:15 scraps remain on most days), so what rct.py alerts on is
exactly the rare event: a **weekday entry slot between 09:00 and 13:00 with ≥2
seats, in Feb–Apr 2027, confirmed "Available"** by the seat-status proc.

- **Check every 10 minutes** (`rct-watch.yml`, :04/:14/:24/… off the hour),
  **08:00–19:00 UK only** — the cron fires across a UTC band covering both GMT
  and BST, and rct.py gates on Europe/London time (DST-safe: BST starts late
  March 2027, mid-window), so no API calls happen at night.
- Each perf+slot is alerted at most once per `alertCooldownH` (config, default
  6h); state in `rct-alerted.json` via the Actions cache. The message also
  lists any non-morning slots free that same day, as a bonus.
- All requirements are knobs in `config-rct.json` (dates, weekday filter, slot
  window, min tickets).
- Stop it: `gh workflow disable rct-watch.yml -R vega-m/almeida-watcher`
- Local dry run: `python3 rct.py --dry-run` (fetches live, sends nothing)
- The daily heartbeat now also covers this watcher (`rct.py --heartbeat`).

## How the Almeida watcher works

The ticketing site (TNEW/Tessitura) loads availability from
`POST https://ticketing.almeida.co.uk/api/products/productionseasons`, which
returns per-performance status. A returned ticket flips a performance from
`isOnSale: false` / "Sold out" to bookable — the watcher alerts on that flip.

- A scheduled job starts a new "shift" every 3 hours; each shift loops for
  ~5h20m inside the job, checking once per minute. Jobs hand over through a
  concurrency group, so there are no gaps and worst-case alert latency is
  ~1 minute.
- **It never stops itself.** Returns often churn (booked, cart expires,
  offered again), so each performance is alerted at most once per 12 hours
  (state kept in `alerted.json` via the Actions cache). To STOP the watcher:
  `gh workflow disable watch.yml -R vega-m/almeida-watcher`
- A **daily heartbeat** (`heartbeat.yml`, 9am UK time) messages the current
  snapshot and warns if the watch workflow is disabled. It also commits a line
  to `STATUS.md`, keeping the repo active so GitHub's 60-day-inactivity rule
  never silently disables the schedules.

## Setup

1. Create the two secrets:

   ```
   gh secret set TELEGRAM_BOT_TOKEN   # paste the bot token from @BotFather
   gh secret set TELEGRAM_CHAT_ID     # your chat id
   ```

2. Test: Actions → **watch** → Run workflow (or run `heartbeat` for the
   daily-style message). You should get a Telegram message.

## Useful commands

```bash
# local dry run (checks live, prints findings, sends nothing)
python3 watcher.py --dry-run

# daily-style check-in without waiting for 9am
gh workflow run heartbeat.yml -R vega-m/almeida-watcher

# stop / re-arm the watcher
gh workflow disable watch.yml -R vega-m/almeida-watcher
gh workflow enable watch.yml -R vega-m/almeida-watcher

# change dates / show / message
$EDITOR config.json
```

## Costs & limits (why this runs forever)

- **Minutes:** the repo is public → GitHub Actions minutes are **unlimited and
  free** on standard runners (the 2,000 min/month free tier applies only to
  private repos). One tiny job per 3h ≈ 24/7 for £0.
- **6h job cap:** handled by the shift handover design.
- **60-day scheduler auto-disable** (repos with no activity): handled by the
  heartbeat's daily `STATUS.md` commit.
- **Load on the theatre's site:** one small POST per minute (~1,440/day) —
  human-refresh scale.

## Notes

- When the ping arrives, move fast — in-demand returns can be gone in
  seconds. The box office (020 7359 4404) can also flag returns for you.
- After you've bought tickets, stop the watcher with the disable command
  above (otherwise it keeps watching until the run ends 31 Oct).
