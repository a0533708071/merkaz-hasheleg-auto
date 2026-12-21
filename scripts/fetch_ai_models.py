#!/usr/bin/env python3
"""Fetch Aurora/Pangu/GraphCast/FourCastNet (NOAA AIWP, IFS-init) for Israel.

Reads only the Israel bbox via HTTP range requests (files are 2-3 GB),
writes ai-models.json next to this script's repo root (site data).
Runs standalone in GitHub Actions twice a day; no Muse needed.
"""
import io, json, sys, datetime
import requests
import h5py

BASE = "https://noaa-oar-mlwp-data.s3.amazonaws.com"
MODELS = [
    ("aurora", "Aurora (מיקרוסופט, AI)", "AURO_v100_IFS"),
    ("pangu", "Pangu-Weather (וואווי, AI)", "PANG_v100_IFS"),
    ("graphcast", "GraphCast (גוגל, AI)", "GRAP_v100_IFS"),
    ("fourcastnet", "FourCastNet (אנבידיה, AI)", "FOUR_v200_IFS"),
]
# Israel bbox on the 0.25deg grid: lat 34.0..29.25, lon 34.0..36.0
LAT0, LAT1 = 224, 244   # (90-34)/.25=224 .. (90-29)/.25=244
LON0, LON1 = 136, 145   # 34/.25=136 .. 36.25/.25=145
LATS = [round(90 - 0.25 * i, 2) for i in range(LAT0, LAT1)]
LONS = [round(0.25 * i, 2) for i in range(LON0, LON1)]
FILL = 1e30

class RangeFile(io.RawIOBase):
    def __init__(self, url):
        self.url = url; self.pos = 0; self.cache = {}
        r = requests.head(url, timeout=30); r.raise_for_status()
        self.size = int(r.headers["Content-Length"])
    def readable(self): return True
    def seekable(self): return True
    def tell(self): return self.pos
    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else self.pos + off if whence == 1 else self.size + off
        return self.pos
    def read(self, n=-1):
        if n < 0: n = self.size - self.pos
        n = min(n, self.size - self.pos)
        if n <= 0: return b""
        out = b""; end = self.pos + n; p = self.pos
        while p < end:
            blk = p // 4194304
            if blk not in self.cache:
                a = blk * 4194304; b = min(a + 4194304, self.size) - 1
                r = requests.get(self.url, headers={"Range": f"bytes={a}-{b}"}, timeout=90)
                r.raise_for_status(); self.cache[blk] = r.content
                if len(self.cache) > 10: self.cache.pop(next(iter(self.cache)))
            data = self.cache[blk]; s = p - blk * 4194304
            take = min(len(data) - s, end - p)
            out += data[s:s + take]; p += take
        self.pos = end; return out
    def readinto(self, b):
        data = self.read(len(b)); b[:len(data)] = data; return len(data)

def recent_runs(prefix):
    """Newest run files via S3 listing (last 3 days), newest first."""
    today = datetime.datetime.now(datetime.timezone.utc).date()
    keys = []
    for back in range(4):
        d = today - datetime.timedelta(days=back)
        r = requests.get(BASE, params={"list-type": "2", "prefix": f"{prefix}/{d:%Y}/{d:%m%d}/"}, timeout=30)
        r.raise_for_status()
        keys += [k.split("</Key>")[0] for k in r.text.split("<Key>")[1:]
                 if k.split("</Key>")[0].endswith("_f000_f240_06.nc")]
    return sorted(keys, reverse=True)[:3]

def clean(a):
    return [[None if abs(float(v)) > FILL else round(float(v), 2) for v in row] for row in a]

def fetch_model(mid, label, prefix):
    # Try IFS-init newest first, then older, then GFS-init: a run file can
    # exist while still incomplete (fill values past step 0).
    candidates = recent_runs(prefix) + recent_runs(prefix.replace("_IFS", "_GFS"))
    h = key = None
    for cand in candidates:
        try:
            hh = h5py.File(io.BufferedReader(RangeFile(f"{BASE}/{cand}"), buffer_size=1048576))
            if abs(float(hh["t2"][4, 233, 141])) < FILL:
                h, key = hh, cand; break
            print(f"{mid}: {cand} incomplete, trying next", flush=True)
        except Exception as e:
            print(f"{mid}: {cand} unreadable ({e}), trying next", flush=True)
    if h is None:
        print(f"{mid}: no usable run", flush=True); return None
    print(f"{mid}: {key}", flush=True)
    times = [int(t) for t in h["time"][:]]
    levels = [int(x) for x in h["level"][:]]
    i850 = levels.index(850)
    t2 = [clean(h["t2"][i, LAT0:LAT1, LON0:LON1] - 273.15) for i in range(len(times))]
    t850 = [clean(h["t"][i, i850, LAT0:LAT1, LON0:LON1] - 273.15) for i in range(len(times))]
    precip = None
    if "apcp" in h:  # GraphCast accumulated precip (m) -> mm per 6h step
        raw = [h["apcp"][i, LAT0:LAT1, LON0:LON1] for i in range(len(times))]
        precip = []
        for i in range(len(times)):
            if i == 0:
                precip.append([[None] * len(LONS) for _ in LATS]); continue
            diff = (raw[i] - raw[i - 1]) * 1000.0
            precip.append([[None if abs(float(v)) > FILL else round(max(float(v), 0.0), 2)
                            for v in row] for row in diff])
    import re as _re
    run = _re.search(r"(\d{10})_f000", key).group(1)
    return {"id": mid, "label": label, "run": run, "times": times,
            "t2": t2, "t850": t850, "precip": precip}

def main():
    out = {"generated": datetime.datetime.now(datetime.timezone.utc).isoformat(),
           "lats": LATS, "lons": LONS, "models": []}
    for mid, label, prefix in MODELS:
        try:
            m = fetch_model(mid, label, prefix)
            if m: out["models"].append(m)
        except Exception as e:
            print(f"{mid}: FAILED {e}", flush=True)
    if not out["models"]:
        print("no models fetched; keeping previous file", flush=True); sys.exit(1)
    with open("ai-models.json", "w") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print("wrote ai-models.json with", [m["id"] for m in out["models"]], flush=True)

if __name__ == "__main__":
    main()
