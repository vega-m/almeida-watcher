#!/usr/bin/env python3
"""Poll Royal Collection Trust for King's Gallery "Queen Elizabeth II: Her Life
in Style" timed-entry slots and alert via Telegram.

tickets.rct.uk (Tessitura Next) fronts a public API gateway — no auth needed:
  GET  {gw}/api/TXN/Performances?productionSeasonId=99895
       -> one "Timed" performance per day; AvailSaleIndicator = on general sale
  GET  {gw}/api/TXN/Performances/ZoneAvailabilities?performanceIds=a,b&modeOfSaleId=11
       -> zones are the 15-minute entry slots of the day; AvailableCount = free tickets
  POST {gw}/api/Custom/Execute  {ProcedureName: "LWP_PERF_ZONE_AVL", perf_no: id}
       -> per-zone seat status; only "Available" rows are actually bookable
          ("Held", "Blacked Out", "Reserved, Paid" etc. are not)

Mornings sell out months ahead ("due to ongoing high demand" — only
late-afternoon scraps remain), so a weekday-morning return is exactly what we
alert on: an entry slot inside [slotFrom..slotTo] on a weekday within
[startDate..endDate] with >= minTickets free seats, confirmed "Available".

Each perf+slot is alerted at most once per alertCooldownH hours (state in
ALERT_STATE_FILE, persisted between runs via actions/cache), because returns
churn. The watcher never disables itself; stop it with:
    gh workflow disable rct-watch.yml -R vega-m/almeida-watcher

Exit codes: 0 = new availability found (and notified) or heartbeat sent,
1 = nothing new, 2 = check failed (network/parse error).
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

GATEWAY = "https://apigatewayeusecondgen-kutygw2gsq-ew.a.run.app"
CONFIG_PATH = Path(os.environ.get("RCT_CONFIG", "") or Path(__file__).parent / "config-rct.json")
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
STATE_PRUNE_S = 7 * 24 * 3600
UK = ZoneInfo("Europe/London")
DEFAULTS = {
    "title": "Queen Elizabeth II: Her Life in Style — King's Gallery",
    "bookingUrl": "https://tickets.rct.uk/product/11/6996",
    "productionSeasonId": 99895,
    "modeOfSaleId": 11,
    "startDate": "2027-02-01",
    "endDate": "2027-04-30",
    "weekdaysOnly": True,
    "slotFrom": "09:00",
    "slotTo": "13:00",
    "minTickets": 2,
    "alertCooldownH": 6,
    "checkFrom": "08:00",
    "checkTo": "19:00",
    "messagePrefix": "🎨 King's Gallery — QEII exhibition: 2+ weekday-morning tickets available!",
}


def hhmm_to_min(s):
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def load_config():
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        cfg.update(json.loads(CONFIG_PATH.read_text()))
    return cfg


def load_state(path):
    try:
        return json.loads(Path(path).read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(path, state):
    Path(path).write_text(json.dumps(state))


def prune(state):
    cutoff = time.time() - STATE_PRUNE_S
    return {k: v for k, v in state.items() if v > cutoff}


def api_get(url):
    req = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": UA}
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def fetch_performances(cfg):
    """All daily timed performances for the production season."""
    url = f"{GATEWAY}/api/TXN/Performances?productionSeasonId={cfg['productionSeasonId']}"
    return api_get(url)


def fetch_zone_availability(cfg, perf_ids):
    """perf_id -> {zone_id(str): (slot_label, AvailableCount)} for entry slots."""
    out = {}
    ids = [str(i) for i in perf_ids]
    for i in range(0, len(ids), 100):
        chunk = ids[i : i + 100]
        url = (
            f"{GATEWAY}/api/TXN/Performances/ZoneAvailabilities"
            f"?performanceIds={','.join(chunk)}&modeOfSaleId={cfg['modeOfSaleId']}"
            f"&constituentId=6000002"
        )
        for z in api_get(url):
            zone = z.get("Zone") or {}
            label = (zone.get("Description") or "").strip()
            try:
                hhmm_to_min(label)  # sanity: must look like HH:MM
            except (ValueError, AttributeError):
                continue
            out.setdefault(str(z.get("PerformanceId")), {})[str(zone["Id"])] = (
                label,
                int(z.get("AvailableCount") or 0),
            )
    return out


def fetch_available_zone_ids(cfg, perf_id):
    """Zone ids whose seat status is 'Available' (actually bookable) per LWP proc."""
    body = json.dumps(
        {
            "ProcedureName": "LWP_PERF_ZONE_AVL",
            "ParameterValues": [{"Name": "perf_no", "Value": str(perf_id)}],
        }
    ).encode()
    req = urllib.request.Request(
        f"{GATEWAY}/api/Custom/Execute",
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": UA},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        rows = json.load(resp)
    return {
        str(r["zone_no"])
        for r in rows
        if (r.get("seat_status_description") or "").strip().lower() == "available"
    }


def on_sale_now(perf):
    """Skip performances whose sale window has closed or not opened yet."""
    now = datetime.now(timezone.utc)
    for key, cmp in (("DefaultEndSaleDateTime", "end"), ("DefaultStartSaleDateTime", "start")):
        try:
            dt = datetime.fromisoformat(perf[key])
        except (KeyError, TypeError, ValueError):
            continue
        if cmp == "end" and dt < now:
            return False
        if cmp == "start" and dt > now:
            return False
    return True


def gather(cfg):
    """Return (findings, other_summary) for the configured window.

    findings: sorted list of dicts {perf_id, date, day, slot, count, extra}
      — weekday (if weekdaysOnly) entry slots in [slotFrom..slotTo] with
        >= minTickets seats, verified 'Available' where checkable.
    other_summary: human string about non-morning slots with >= minTickets
      anywhere in the window (context for the message/heartbeat).
    """
    perf_ids = []
    meta = {}
    for p in fetch_performances(cfg):
        date = (p.get("Date") or "")[:10]
        if not (cfg["startDate"] <= date <= cfg["endDate"]):
            continue
        if p.get("AvailSaleIndicator") is not True or not on_sale_now(p):
            continue
        pid = str(p["Id"])
        perf_ids.append(pid)
        try:
            day = datetime.strptime(date, "%Y-%m-%d").strftime("%a %d %b %Y")
        except ValueError:
            day = date
        meta[pid] = {"date": date, "day": day, "weekday": datetime.strptime(date, "%Y-%m-%d").weekday() < 5}

    zones = fetch_zone_availability(cfg, perf_ids)

    lo, hi = hhmm_to_min(cfg["slotFrom"]), hhmm_to_min(cfg["slotTo"])
    minimum = int(cfg["minTickets"])

    # candidate slots per perf (morning window) + any-time counts for context
    candidates = {}  # perf_id -> {zone_id: (slot, count)}
    any_slots = {}   # perf_id -> [(slot, count)] count >= minimum, any time
    for pid, zmap in zones.items():
        info = meta.get(pid)
        if not info:
            continue
        if cfg["weekdaysOnly"] and not info["weekday"]:
            continue
        for zone_id, (slot, count) in zmap.items():
            if count >= minimum:
                any_slots.setdefault(pid, []).append((slot, count))
            if lo <= hhmm_to_min(slot) <= hi and count >= minimum:
                candidates.setdefault(pid, {})[zone_id] = (slot, count)

    findings = []
    for pid, slots in candidates.items():
        # verify with the seat-status proc; on failure keep slots unverified
        # (missing a ticket is worse than a rare false alarm)
        try:
            bookable = fetch_available_zone_ids(cfg, pid)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
            print(f"slot verification failed for perf {pid}: {exc}; trusting counts")
            bookable = None
        extras = sorted(
            (s, c) for s, c in any_slots.get(pid, []) if not (lo <= hhmm_to_min(s) <= hi)
        )
        for zone_id, (slot, count) in sorted(slots.items(), key=lambda kv: hhmm_to_min(kv[1][0])):
            if bookable is not None and zone_id not in bookable:
                continue
            findings.append(
                {
                    "key": f"{pid}:{zone_id}",
                    "perf_id": pid,
                    "date": meta[pid]["date"],
                    "day": meta[pid]["day"],
                    "slot": slot,
                    "count": count,
                    "extra": ", ".join(f"{s} ({c})" for s, c in extras),
                }
            )
    findings.sort(key=lambda f: (f["date"], hhmm_to_min(f["slot"])))

    other_dates = sorted(meta[p]["date"] for p in any_slots if meta.get(p))
    other_summary = (
        f"{len(other_dates)} date(s) in the window have >= {minimum} tickets at "
        f"some (non-matching) entry time; earliest: {other_dates[0]}"
        if other_dates
        else "no entry slots with >= "
        + str(minimum)
        + " tickets anywhere in the window"
    )
    return findings, other_summary


def outside_check_hours(cfg):
    """True between checkTo and checkFrom UK time (tickets don't drop at night).
    The cron fires across a UTC band covering both GMT and BST; this gate is
    what keeps the real checks pinned to 08:00–19:00 Europe/London."""
    now = datetime.now(UK)
    hm = now.strftime("%H:%M")
    return not (cfg["checkFrom"] <= hm <= cfg["checkTo"]), hm


def send_text(cfg, text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not token or not chat_id:
        # Never treat this as success: the caller must keep retrying so a
        # found ticket is not lost to a silent skip.
        raise RuntimeError("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps(
            {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
        ).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                resp.read()
            print("Telegram notification sent")
            return
        except urllib.error.URLError as exc:
            print(f"Telegram send failed (attempt {attempt + 1}): {exc}")
            time.sleep(5 * (attempt + 1))
    raise RuntimeError("could not deliver Telegram notification")


def notify(cfg, findings):
    lines = [cfg["messagePrefix"], ""]
    for f in findings:
        extra = f" — also free that day: {f['extra']}" if f["extra"] else ""
        lines.append(f"🎫 {f['day']} — {f['slot']} entry ({f['count']} tickets){extra}")
    lines += ["", f"Book now: {cfg['bookingUrl']}", "Returns go fast — the slot disappears once someone checks out."]
    send_text(cfg, "\n".join(lines))


def state_path():
    return os.environ.get(
        "ALERT_STATE_FILE", str(Path(__file__).parent / "rct-alerted.json")
    )


def main():
    cfg = load_config()
    args = set(sys.argv[1:])
    path = state_path()

    # Only the scheduled check is time-gated; manual runs (--dry-run,
    # --test-notify) and the daily heartbeat always execute.
    if not args & {"--dry-run", "--test-notify", "--heartbeat"}:
        outside, hm = outside_check_hours(cfg)
        if outside:
            print(f"{hm} UK outside {cfg['checkFrom']}–{cfg['checkTo']} check hours; skipping")
            return 0

    if "--test-notify" in args:
        notify(
            cfg,
            [{"day": "test day", "slot": "10:15", "count": 2, "extra": "", "perf_id": "test", "date": "1970-01-01", "key": "test"}],
        )
        return 0

    try:
        findings, other_summary = gather(cfg)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
        print(f"check failed: {exc}")
        return 2

    for f in findings:
        extra = f" (also that day: {f['extra']})" if f["extra"] else ""
        print(f"available: {f['day']} — {f['slot']} entry, {f['count']} tickets{extra}")

    if "--heartbeat" in args:
        state = load_state(path)
        cutoff = time.time() - float(cfg["alertCooldownH"]) * 3600
        if findings:
            parts = [
                f"{f['day']} {f['slot']} ({f['count']})"
                + (" — alerted recently" if float(state.get(f["key"], 0)) > cutoff else "")
                for f in findings
            ]
            snapshot = "MATCHING SLOTS: " + "; ".join(parts)
        else:
            snapshot = "no weekday-morning availability right now"
        state = os.environ.get("RCT_STATE", "unknown")
        text = (
            f"💓 QEII gallery check-in — rct-watch workflow: {state}. "
            f"Requirement: ≥{cfg['minTickets']} tickets, "
            f"{'weekday' if cfg['weekdaysOnly'] else 'any'} "
            f"{cfg['slotFrom']}–{cfg['slotTo']}, {cfg['startDate']}→{cfg['endDate']}. "
            f"{snapshot}. Beyond the morning filter: {other_summary}."
        )
        if state != "active":
            text += "\n⚠️ Re-arm it: gh workflow enable rct-watch.yml -R vega-m/almeida-watcher"
        print(text)
        send_text(cfg, text)
        return 0

    if not findings:
        print(f"no matching slots ({time.strftime('%Y-%m-%d %H:%M:%S')}); {other_summary}")
        return 1

    if "--dry-run" in args:
        print("dry run: would notify")
        return 0

    state = load_state(path)
    cutoff = time.time() - float(cfg["alertCooldownH"]) * 3600
    fresh = [f for f in findings if float(state.get(f["key"], 0)) < cutoff]
    if not fresh:
        print(
            f"all {len(findings)} matching slot(s) alerted within the last "
            f"{cfg['alertCooldownH']}h; staying quiet"
        )
        return 1

    notify(cfg, fresh)
    now = time.time()
    for f in fresh:
        state[f["key"]] = now
    save_state(path, prune(state))
    return 0


if __name__ == "__main__":
    sys.exit(main())
