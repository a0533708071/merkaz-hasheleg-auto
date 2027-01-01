#!/usr/bin/env python3
"""Server-side trend history for מרכז השלג (עולה/יורד vs previous run).

Runs in GitHub Actions every 6 hours, independent of Muse and of whether
anyone opened the site. For each main place it fetches the 8 ensemble
systems from Open-Meteo, counts snow-supporting members per day with
EXACTLY the site's logic (ewMemberDay/ewCountDays in site/index.html,
including the 3° surface threshold for members with no aloft data,
ICON-EU/UKMO), and rolls the result into trend-history.json at the repo
root: per place, per model, {current:{init,days:{date:pct}}, previous:{...}}
— the same store shape the site keeps in localStorage. The site reads the
file from raw.githubusercontent and uses it as `prev` when the chosen
place matches; other places keep the localStorage fallback.

Stdlib only. A place whose fetch fails keeps its old entry; the script
exits 1 (keeping the previous file) only if every place failed.
"""
import json, re, sys, datetime, urllib.request, urllib.parse
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "trend-history.json"
TZ = ZoneInfo("Asia/Jerusalem")

# Same places/coords/elevations as the site (QUICK + Hermon lower cable car),
# so the site can match the chosen place exactly.
PLACES = [
    ("ביתר עילית", 31.696, 35.116, 737),
    ("ירושלים", 31.769, 35.216, 786),
    ("צפת", 32.965, 35.498, 779),
    ("חברון", 31.532, 35.099, 930),
    ("אפרת", 31.654, 35.149, 900),
    ("אריאל", 32.106, 35.178, 560),
    ("הר מירון", 32.997, 35.411, 1208),
    ("חרמון — אתר הסקי (רכבל תחתון)", 33.313, 35.778, 1600),
    ("חרמון — רכבל עליון", 33.320, 35.782, 2040),
    ("מג'דל שמס", 33.268, 35.769, 1130),
    ("בוקעתא", 33.203, 35.778, 1080),
    ("מסעדה", 33.232, 35.765, 950),
    ("עין קיניה", 33.240, 35.736, 890),
    ("נווה אטי״ב", 33.262, 35.742, 1000),
    ("מרום גולן", 33.132, 35.775, 980),
    ("אלוני הבשן", 33.053, 35.848, 1080),
    ("קצרין", 32.992, 35.691, 330),
    ("מטולה", 33.280, 35.578, 500),
    ("קרית שמונה", 33.207, 35.571, 150),
    ("משגב עם", 33.247, 35.554, 735),
    ("מנרה", 33.195, 35.541, 810),
    ("מלכיה", 33.098, 35.509, 675),
    ("יראון", 33.074, 35.455, 670),
    ("ברעם", 33.043, 35.415, 750),
    ("סאסא", 33.028, 35.397, 855),
    ("בית ג'ן", 32.965, 35.380, 920),
    ("חורפיש", 33.018, 35.348, 650),
    ("פקיעין", 32.977, 35.332, 555),
    ("מעלות תרשיחא", 33.016, 35.272, 465),
    ("כפר ורדים", 32.997, 35.275, 600),
    ("כרמיאל", 32.915, 35.296, 300),
    ("נוף הגליל", 32.710, 35.325, 490),
    ("נצרת", 32.702, 35.298, 350),
    ("ראש פינה", 32.969, 35.542, 400),
    ("חצור הגלילית", 32.982, 35.543, 385),
    ("טבריה", 32.795, 35.531, 0),
    ("אלון שבות", 31.656, 35.116, 920),
    ("קרית ארבע", 31.524, 35.114, 900),
    ("תקוע", 31.630, 35.215, 770),
    ("נוקדים", 31.598, 35.245, 565),
    ("סוסיא", 31.399, 35.158, 785),
    ("עתניאל", 31.440, 35.016, 640),
    ("בית חגי", 31.495, 35.074, 845),
    ("צור הדסה", 31.724, 35.093, 730),
    ("מבשרת ציון", 31.803, 35.155, 745),
    ("הר אדר", 31.845, 35.140, 670),
    ("גבעת זאב", 31.858, 35.168, 710),
    ("מעלה אדומים", 31.777, 35.298, 510),
    ("בית אל", 31.945, 35.222, 855),
    ("פסגות", 31.958, 35.260, 820),
    ("כוכב השחר", 31.935, 35.340, 690),
    ("מעלה מכמש", 31.865, 35.305, 510),
    ("שילה", 32.055, 35.290, 705),
    ("עלי", 32.073, 35.268, 685),
    ("יצהר", 32.178, 35.260, 710),
    ("הר ברכה", 32.189, 35.272, 750),
    ("איתמר", 32.176, 35.313, 565),
    ("אלון מורה", 32.247, 35.319, 520),
    ("קדומים", 32.215, 35.159, 445),
    ("קרני שומרון", 32.177, 35.098, 340),
    ("עמנואל", 32.161, 35.145, 445),
    ("אלקנה", 32.110, 35.032, 215),
    ("בית אריה", 32.035, 35.049, 310),
    ("מודיעין עילית", 31.931, 35.044, 330),
    ("בית שמש", 31.731, 34.993, 280),
    ("ערד", 31.259, 35.213, 610),
    ("מצפה רמון", 30.609, 34.801, 855),
    ("דימונה", 31.065, 35.033, 555),
    ("ירוחם", 30.988, 34.930, 495),
    ("באר שבע", 31.252, 34.791, 285),
    ("מיתר", 31.327, 34.933, 390),
    ("להבים", 31.374, 34.815, 310),
    ("תל אביב-יפו", 32.081, 34.781, 15),
    ("חיפה", 32.813, 34.999, 100),
    ("נתניה", 32.329, 34.857, 25),
    ("אשדוד", 31.804, 34.655, 25),
    ("אשקלון", 31.668, 34.574, 50),
    ("ראשון לציון", 31.973, 34.792, 60),
    ("פתח תקווה", 32.087, 34.887, 60),
    ("בני ברק", 32.083, 34.833, 40),
    ("רמת גן", 32.068, 34.824, 50),
    ("חולון", 32.015, 34.774, 30),
    ("הרצליה", 32.166, 34.843, 35),
    ("כפר סבא", 32.175, 34.907, 70),
    ("רעננה", 32.185, 34.870, 80),
    ("מודיעין", 31.898, 35.010, 250),
    ("לוד", 31.951, 34.888, 60),
    ("רמלה", 31.929, 34.865, 90),
    ("רחובות", 31.892, 34.811, 80),
    ("עכו", 32.927, 35.083, 15),
    ("נהריה", 33.006, 35.098, 15),
    ("עפולה", 32.610, 35.289, 80),
    ("בית שאן", 32.497, 35.497, 0),
    ("אילת", 29.558, 34.948, 15),
]

# id, suffix, meta, minMembers — copied from ENS in site/index.html.
MODELS = [
    ("ecmwf_ifs025", "ecmwf_ifs025_ensemble", "ecmwf_ifs025_ensemble", 40),
    ("gfs05", "ncep_gefs05", "ncep_gefs05", 25),
    ("gem_global", "gem_global_ensemble", "cmc_gem_geps", 16),
    ("icon_seamless_eps", "icon_seamless_eps", "dwd_icon_eu_eps_native", 32),
    ("ukmo_global_ensemble_20km", "ukmo_global_ensemble_20km", "ukmo_global_ensemble_20km", 14),
    ("ecmwf_aifs025_ensemble", "ecmwf_aifs025_ensemble", "ecmwf_aifs025_ensemble", 40),
    ("google_weathernext2_ensemble", "google_weathernext2_ensemble", "google_weathernext2_ensemble", 50),
    ("ncep_aigefs025", "ncep_aigefs025", "ncep_aigefs025", 25),
]
VARS = ["temperature_2m", "precipitation", "temperature_850hPa", "freezing_level_height"]
# Site thresholds (ewConfig): dailyPrecipMinMm 1.0, wetStepMinMm 0.2,
# t850MaxC -3.0, freezingLevelMaxM elev+163, t2mMaxC 2.0 (3.0 no-aloft),
# coverage minStepsPerDay 6, minMemberFraction 0.8.
MIN_STEPS, MIN_FRAC = 6, 0.8


def get_json(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": "merkaz-hasheleg-trend/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def is_num(x):
    return isinstance(x, (int, float)) and x == x and abs(x) != float("inf")


def members(hourly, suffix):
    """ewMembers: control '<var>_<suffix>', others '<var>_memberNN_<suffix>'."""
    re_m = re.compile(r"^(" + "|".join(VARS) + r")(?:_member(\d{2}))?_" + re.escape(suffix) + r"$")
    out = {}
    for k, v in hourly.items():
        m = re_m.match(k)
        if not m:
            continue
        out.setdefault(m.group(2) or "00", {})[m.group(1)] = v
    return [out[k] for k in sorted(out)]


def cold_at(mem, i, elev):
    """ewColdAt, including the 3° surface threshold when no aloft data."""
    if "_noAloft" not in mem:
        mem["_noAloft"] = not (
            any(is_num(x) for x in mem.get("temperature_850hPa") or [])
            or any(is_num(x) for x in mem.get("freezing_level_height") or [])
        )
    t850 = (mem.get("temperature_850hPa") or [None] * (i + 1))[i]
    fz = (mem.get("freezing_level_height") or [None] * (i + 1))[i]
    t2 = (mem.get("temperature_2m") or [None] * (i + 1))[i]
    t2_max = 3.0 if mem["_noAloft"] else 2.0
    return (
        (is_num(t850) and t850 <= -3.0)
        or (is_num(fz) and fz <= elev + 163)
        or (is_num(t2) and t2 <= t2_max)
    )


def member_day(mem, idx, elev):
    """ewMemberDay: True / False / None (not countable)."""
    p = mem.get("precipitation")
    if not p:
        return None
    steps = [i for i in idx if is_num(p[i])]
    if len(steps) < MIN_STEPS:
        return None
    if not any(
        is_num((mem.get(v) or [None] * (i + 1))[i])
        for i in steps
        for v in ("temperature_850hPa", "freezing_level_height", "temperature_2m")
    ):
        return None
    if sum(p[i] for i in steps) < 1.0 - 1e-9:
        return False
    return any(
        p[i] >= 0.2 - 1e-9 and (cold_at(mem, i, elev) or (i > 0 and cold_at(mem, i - 1, elev)))
        for i in steps
    )


def count_days(j, elev, today):
    """ewCountDays: {model_id: {date: pct}} for lead 0..15."""
    times = j["hourly"]["time"]
    by_day = {}
    for i, t in enumerate(times):
        by_day.setdefault(t[:10], []).append(i)
    out = {}
    for mid, suffix, _meta, min_members in MODELS:
        mems = members(j["hourly"], suffix)
        days = {}
        if len(mems) >= min_members:
            for date, idx in by_day.items():
                lead = (datetime.date.fromisoformat(date) - today).days
                if lead < 0 or lead > 15:
                    continue
                res = [member_day(m, idx, elev) for m in mems]
                res = [r for r in res if r is not None]
                if len(res) < -(-len(mems) * 4 // 5):  # ceil(len*0.8)
                    continue
                days[date] = round(1000 * sum(res) / len(res)) / 10
        out[mid] = days
    return out


def fetch_inits():
    inits = {}
    for mid, _suffix, meta, _min in MODELS:
        try:
            m = get_json(f"https://ensemble-api.open-meteo.com/data/{meta}/static/meta.json", 20)
            t = m.get("last_run_initialisation_time")
            inits[mid] = t if isinstance(t, int) and 1.6e9 < t < 4e9 else None
        except Exception:
            inits[mid] = None
    return inits


def fetch_chunk(chunk):
    """One multi-location request; returns list aligned with chunk."""
    params = {
        "latitude": ",".join(str(c[1]) for c in chunk),
        "longitude": ",".join(str(c[2]) for c in chunk),
        "elevation": ",".join(str(c[3]) for c in chunk),
        "timezone": "Asia/Jerusalem", "forecast_days": 16,
        "temporal_resolution": "hourly_3", "hourly": ",".join(VARS),
        "models": ",".join(m[0] for m in MODELS),
    }
    url = "https://ensemble-api.open-meteo.com/v1/ensemble?" + urllib.parse.urlencode(params)
    j = get_json(url, 120)
    if isinstance(j, dict):
        j = [j]
    if len(j) != len(chunk):
        raise ValueError(f"expected {len(chunk)} locations, got {len(j)}")
    return j


def roll(store, inits, counted):
    """ewRollRuns, same semantics as the site."""
    cur = dict((store or {}).get("current") or {})
    prev = dict((store or {}).get("previous") or {})
    for mid, _s, _m, _min in MODELS:
        init = inits.get(mid)
        if not isinstance(init, int):
            continue
        if cur.get(mid) and cur[mid].get("init") != init and cur[mid].get("init", 0) < init:
            prev[mid] = cur[mid]
        if not cur.get(mid) or cur[mid].get("init", 0) <= init:
            cur[mid] = {"init": init, "days": counted.get(mid) or {}}
    return {"current": cur, "previous": prev}


def main():
    old = {}
    if OUT.exists():
        try:
            old = json.loads(OUT.read_text(encoding="utf-8"))
        except Exception:
            old = {}
    places = dict(old.get("places") or {})
    today = datetime.datetime.now(TZ).date()
    ok = 0
    inits = fetch_inits()
    for start in range(0, len(PLACES), 8):
        chunk = PLACES[start:start + 8]
        try:
            results = fetch_chunk(chunk)
        except Exception as e:
            print(f"chunk {start}: FAILED ({e}) — keeping previous entries", file=sys.stderr)
            continue
        for (name, lat, lon, elev), j in zip(chunk, results):
            key = f"{lat:.3f},{lon:.3f},{elev}"
            try:
                if not isinstance(j.get("hourly", {}).get("time"), list):
                    raise ValueError("bad ensemble response")
                counted = count_days(j, elev, today)
                if not any(counted.values()):
                    raise ValueError("no countable model")
                store = roll(places.get(key), inits, counted)
                places[key] = {"name": name, "lat": lat, "lon": lon, "elev": elev, **store}
                ok += 1
            except Exception as e:
                print(f"{name}: FAILED ({e}) — keeping previous entry", file=sys.stderr)
        print(f"chunk {start}: ok so far {ok}")
    if ok == 0:
        print("all places failed; keeping previous file", file=sys.stderr)
        return 1
    data = {
        "updated": datetime.datetime.now(TZ).isoformat(timespec="seconds"),
        "places": places,
    }
    OUT.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"wrote {OUT} ({ok}/{len(PLACES)} places, {OUT.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
