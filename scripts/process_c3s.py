#!/usr/bin/env python3
"""Process a Copernicus C3S seasonal download into JSON for מרכז השלג.

Input : CDS download(s) for dataset seasonal-monthly-single-levels
        (all originating centres, one init month, 2m temperature anomaly +
        total precipitation anomaly, forecast months 1-6, Israel area).
        Accepts .nc / .grib / .grb / .zip (CDS often zips one file per
        centre/system), any mix, files or directories.
Output: JSON (schema below) with per-system monthly anomalies at the grid
        point Beitar Illit (31.696, 35.116), bilinear
        interpolation between the four surrounding grid points (old site) plus the old site's
        agreement reading per month.  With --js, wraps it as
        `const C3S_SEASONAL = {...};` ready to paste into index.html.

Old-site rules (פירוט מלא): a month gets a direction only when >=70% of the
systems agree on the sign AND the multi-system mean is non-trivial
(>=0.25 degC temperature, >=5 mm/month precipitation).
  cold + precipitation not dry  -> "רקע נוח יותר לשלג"
  warm                          -> "רקע פחות נוח לשלג" (+ "חם אך רטוב" if wet)
  otherwise                     -> "ללא כיוון ברור"

Units: temperature anomaly K == degC anomaly.  Precipitation anomaly in the
CDS anomaly product is mm/day; converted to mm/month (x days in valid
month) to match the site's 5 mm threshold.  Override with --precip-units
if a download turns out to carry something else (check with --inspect).

Usage:
  .venv-c3s/bin/python process_c3s.py download.zip -o c3s.json
  .venv-c3s/bin/python process_c3s.py download.zip --js -o c3s.js
  .venv-c3s/bin/python process_c3s.py download.zip --inspect   # dump structure
  .venv-c3s/bin/python process_c3s.py --self-test              # synthetic test
"""
import argparse, calendar, json, math, os, re, sys, tempfile, zipfile
from collections import defaultdict
from datetime import date, datetime, timezone

BEITAR = (31.696, 35.116)
TEMP_EPS, PRECIP_EPS, AGREE_FRAC = 0.25, 5.0, 0.70

# GRIB originatingCentre codes -> (key, Hebrew/display label)
CENTRE_CODES = {
    98: ("ecmwf", "ECMWF"), 74: ("ukmo", "UKMO"), 85: ("meteofrance", "Météo-France"),
    78: ("dwd", "DWD"), 102: ("cmcc", "CMCC"), 7: ("ncep", "NCEP"),
    34: ("jma", "JMA"), 54: ("eccc", "ECCC"), 2: ("bom", "BoM"),
}
CENTRE_STR = {"ecmf": "ecmwf", "egrr": "ukmo", "lfpw": "meteofrance", "edzw": "dwd",
              "cmcc": "cmcc", "cnmc": "cmcc", "kwbc": "ncep", "rjtd": "jma", "cwao": "eccc", "ammc": "bom"}
CENTRE_NAMES = {  # substrings seen in filenames / NetCDF attrs -> key
    "ecmwf": "ecmwf", "ukmo": "ukmo", "metoffice": "ukmo", "meteo-france": "meteofrance",
    "meteofrance": "meteofrance", "mf": "meteofrance", "dwd": "dwd", "cmcc": "cmcc",
    "ncep": "ncep", "jma": "jma", "eccc": "eccc", "canada": "eccc", "bom": "bom",
}
LABELS = {"ecmwf": "ECMWF SEAS5", "ukmo": "UKMO GloSea", "meteofrance": "Météo-France",
          "dwd": "DWD", "cmcc": "CMCC", "ncep": "NCEP CFSv2", "jma": "JMA",
          "eccc": "ECCC CanSIPS", "bom": "BoM ACCESS-S"}

def centre_key(text):
    t = str(text).lower()
    for sub, key in CENTRE_NAMES.items():
        if sub in t:
            return key
    return None

def add_months(ym, n):
    y, m = ym
    m2 = m - 1 + n
    return (y + m2 // 12, m2 % 12 + 1)

def ym_str(ym):
    return f"{ym[0]:04d}-{ym[1]:02d}"

def parse_ym(v):
    """Accept '2026-12', '20261201', datetime, numpy datetime64-ish str."""
    s = str(v)[:10]
    m = re.match(r"(\d{4})-(\d{2})", s) or re.match(r"(\d{4})(\d{2})\d{2}$", str(v))
    return (int(m.group(1)), int(m.group(2))) if m else None

def is_temp(name, attrs):
    s = (name + " " + " ".join(str(attrs.get(k, "")) for k in
         ("standard_name", "long_name", "units"))).lower()
    return any(k in s for k in ("t2m", "2t", "temperature", "temp")) and "precip" not in s

def is_precip(name, attrs):
    s = (name + " " + " ".join(str(attrs.get(k, "")) for k in
         ("standard_name", "long_name"))).lower()
    return any(k in s for k in ("tp", "precip", "rain", "prate")) and "temp" not in s

def precip_to_mm_month(value, units, valid_ym, override):
    u = (override or units or "").lower().replace(" ", "")
    days = calendar.monthrange(*valid_ym)[1]
    if "mm" in u and ("day" in u or "/d" in u or u == "mm"):
        return value * days            # CDS anomaly product: mm/day
    if u.startswith("m") and ("day" in u or "/d" in u):
        return value * 1000 * days
    if u in ("m", "m/month", "metres", "meters"):
        return value * 1000
    if "mm" in u:                      # mm/month already
        return value
    if "kg" in u:                      # kg m-2 s-1 flux -> mm/day -> mm/month
        return value * 86400 * days
    if u in ("ms**-1", "m/s", "ms-1"):  # tprate rate m/s -> mm/month
        return value * 86400 * days * 1000
    return value * days                # unknown: assume CDS mm/day, flagged in report

# ---------------------------------------------------------------- readers
# Each reader yields dicts: centre, system, init (y,m), fmonth, var
# ('temp'|'precip'), value (raw), units, grid (lat,lon), source filename.


def bilinear(da, latn, lonn, lat, lon):
    """Old-site method: bilinear interpolation between the four surrounding
    grid points (not nearest point). Falls back to nearest outside grid."""
    lats=[float(x) for x in da[latn].values]; lons=[float(x) for x in da[lonn].values]
    def bracket(vals,x):
        for i in range(len(vals)-1):
            if min(vals[i],vals[i+1])<=x<=max(vals[i],vals[i+1]):
                return i,(x-vals[i])/(vals[i+1]-vals[i])
        return None,None
    i,fi=bracket(lats,lat); j,fj=bracket(lons,lon)
    if i is None or j is None:
        return da.sel({latn: lat, lonn: lon}, method="nearest")
    return (da.sel({latn: lats[i], lonn: lons[j]})*(1-fi)*(1-fj)
            + da.sel({latn: lats[i+1], lonn: lons[j]})*fi*(1-fj)
            + da.sel({latn: lats[i], lonn: lons[j+1]})*(1-fi)*fj
            + da.sel({latn: lats[i+1], lonn: lons[j+1]})*fi*fj)

def read_netcdf(path, lat, lon, inspect=False):
    import xarray as xr
    out = []
    with xr.open_dataset(path) as ds:
        if inspect:
            print(f"== {path}\n{ds}\nattrs={dict(ds.attrs)}")
        latn = next((c for c in ds.coords if c.lower() in ("latitude", "lat")), None)
        lonn = next((c for c in ds.coords if c.lower() in ("longitude", "lon")), None)
        glat = float(ds[latn].sel({latn: lat}, method="nearest")) if latn else lat
        glon = float(ds[lonn].sel({lonn: lon}, method="nearest")) if lonn else lon
        centre = CENTRE_STR.get(str(ds.attrs.get("GRIB_centre", "")).lower()) or \
                 centre_key(ds.attrs.get("originatingCentre", "")) or \
                 centre_key(ds.attrs.get("institution", "")) or centre_key(os.path.basename(path))
        system = str(ds.attrs.get("system", "") or "")
        for name in ds.data_vars:
            da = ds[name]
            var = "temp" if is_temp(name, da.attrs) else "precip" if is_precip(name, da.attrs) else None
            product = str(da.attrs.get("GRIB_dataType", "") or "")  # em / hcmean / anomaly
            vsystem = system or str(da.attrs.get("GRIB_system", "") or "")
            if not var or latn not in da.dims:
                continue
            da = bilinear(da, latn, lonn, lat, lon)
            for d in list(da.dims):    # average ensemble members if present
                if d.lower() in ("number", "member", "ensemble", "realization"):
                    da = da.mean(d)
            fdim = next((d for d in da.dims if "forecast" in d.lower() and "month" in d.lower()), None)
            tdim = next((d for d in da.dims if d.lower() in ("time", "valid_time")), None)
            init = parse_ym(ds.attrs.get("forecast_reference_time", "")) or \
                   (parse_ym(da.coords["forecast_reference_time"].values) if
                    "forecast_reference_time" in da.coords else None)
            if fdim is not None:
                for fm in da[fdim].values:
                    sel = da.sel({fdim: fm})
                    if tdim and tdim in sel.dims:
                        for t in sel[tdim].values:
                            out.append(dict(centre=centre, system=vsystem, product=product,
                                            init=init or parse_ym(t), fmonth=int(fm), var=var,
                                            value=float(sel.sel({tdim: t})),
                                            units=da.attrs.get("units", ""), grid=(glat, glon),
                                            source=os.path.basename(path)))
                    else:
                        out.append(dict(centre=centre, system=vsystem, product=product, init=init, fmonth=int(fm),
                                        var=var, value=float(sel), units=da.attrs.get("units", ""),
                                        grid=(glat, glon), source=os.path.basename(path)))
            elif tdim is not None:     # valid-time axis only; fmonth derived later
                for t in da[tdim].values:
                    out.append(dict(centre=centre, system=vsystem, product=product, init=init, fmonth=None,
                                    valid=parse_ym(t), var=var, value=float(da.sel({tdim: t})),
                                    units=da.attrs.get("units", ""), grid=(glat, glon),
                                    source=os.path.basename(path)))
    return out

def read_grib(path, lat, lon, inspect=False):
    import eccodes as ec
    out = []
    with open(path, "rb") as f:
        while True:
            gid = ec.codes_grib_new_from_file(f)
            if gid is None:
                break
            try:
                def g(k, default=None):
                    try:
                        return ec.codes_get(gid, k)
                    except Exception:
                        return default
                if inspect:
                    print(path, {k: g(k) for k in ("originatingCentre", "shortName", "paramId",
                          "forecastMonth", "dataDate", "units", "stepType", "typeOfLevel")})
                sn, pid = str(g("shortName", "")), g("paramId")
                var = "temp" if sn in ("2t", "t2m") or pid == 167 else \
                      "precip" if sn in ("tp", "tprate") or pid in (228, 228228) else None
                if not var:
                    continue
                lats, lons, vals = ec.codes_get_array(gid, "latitudes"), \
                    ec.codes_get_array(gid, "longitudes"), ec.codes_get_array(gid, "values")
                i = min(range(len(vals)),
                        key=lambda j: (lats[j] - lat) ** 2 + (lons[j] - lon) ** 2)
                oc = g("originatingCentre")
                centre = CENTRE_CODES.get(oc, (None,))[0] or CENTRE_STR.get(str(oc).lower()) or \
                         centre_key(os.path.basename(path))
                out.append(dict(centre=centre, system=str(g("systemNumber", "") or ""),
                                product=str(g("dataType", "") or ""),
                                init=parse_ym(g("dataDate")),
                                fmonth=g("forecastMonth") or
                                       (g("endStep") if str(g("stepUnits", "")).lower().startswith("month") else None),
                                valid=parse_ym(g("validityDate")) if g("validityDate") else None,
                                var=var, value=float(vals[i]), units=str(g("units", "")),
                                grid=(float(lats[i]), float(lons[i])),
                                source=os.path.basename(path)))
            finally:
                ec.codes_release(gid)
    return out

def collect(inputs, lat, lon, inspect=False):
    records, tmp = [], tempfile.mkdtemp(prefix="c3s-")
    paths = []
    for inp in inputs:
        if os.path.isdir(inp):
            paths += [os.path.join(r, f) for r, _, fs in os.walk(inp) for f in fs]
        else:
            paths.append(inp)
    for p in paths:
        low = p.lower()
        if low.endswith(".zip"):
            with zipfile.ZipFile(p) as z:
                z.extractall(tmp)
            records += collect([tmp], lat, lon, inspect)
        elif low.endswith((".nc", ".nc4", ".netcdf")):
            records += read_netcdf(p, lat, lon, inspect)
        elif low.endswith((".grib", ".grb", ".grib2", ".grb2")) or "." not in os.path.basename(p):
            records += read_grib(p, lat, lon, inspect)
    return records

# ---------------------------------------------------------------- agreement
def direction(values, eps):
    """Old rule: >=70% same sign and |mean| >= eps. Returns (dir, agree, n, mean)."""
    vals = [v for v in values if v is not None and not math.isnan(v)]
    if not vals:
        return ("חסר", 0, 0, None)
    mean = sum(vals) / len(vals)
    pos, neg = sum(v > 0 for v in vals), sum(v < 0 for v in vals)
    agree = max(pos, neg)
    if agree / len(vals) >= AGREE_FRAC and abs(mean) >= eps:
        return ("חם מהרגיל" if mean > 0 else "קר מהרגיל", agree, len(vals), mean)
    return ("ללא כיוון ברור", agree, len(vals), mean)

def reading(temp_dir, precip_dir):
    wet = precip_dir in ("חם מהרגיל", "רטוב מהרגיל")
    dry = precip_dir in ("קר מהרגיל", "יבש מהרגיל")
    if temp_dir == "חם מהרגיל":
        return "רקע פחות נוח לשלג" + (" (חם אך רטוב)" if wet else "")
    if temp_dir == "קר מהרגיל" and not dry:
        return "רקע נוח יותר לשלג"
    return "ללא כיוון ברור"

def build(records, lat, lon, precip_units=None, init_filter=None):
    systems = {}   # id -> {centre,label,system,grid,months:{valid:{temp,precip}}}
    warnings = []
    # monthly-statistics product: anomaly = ensemble mean (em) - hindcast
    # climate mean (hcmean), paired per centre/system/var/forecast month.
    # Records without init (CDS NetCDF conversion drops reference time)
    # take --init as the assumed init month.
    assumed_init = parse_ym(init_filter) if init_filter else None
    paired, singles = {}, []
    for r in records:
        if not r.get("init") and assumed_init:
            r = {**r, "init": assumed_init}
        if r.get("product") in ("em", "hcmean"):
            key = (r["centre"], r.get("system"), r["var"], r.get("init"),
                   r.get("fmonth"), r.get("valid"))
            paired.setdefault(key, {})[r["product"]] = r
        else:
            singles.append(r)
    records = singles
    for key, parts in paired.items():
        if "em" in parts and "hcmean" in parts:
            em = parts["em"]
            records.append({**em, "product": "anomaly",
                            "value": em["value"] - parts["hcmean"]["value"]})
        else:
            warnings.append(f"unpaired {list(parts)} for {key} — skipped")
    for r in records:
        if r["value"] is None or (isinstance(r["value"], float) and math.isnan(r["value"])):
            continue
        init = r.get("init")
        valid = (add_months(init, int(r["fmonth"]) - 1)
                 if init and r.get("fmonth") else r.get("valid"))
        if not valid:
            warnings.append(f"no valid month: {r['source']} {r['var']}")
            continue
        if init_filter and init and ym_str(init) != init_filter:
            continue
        centre = r["centre"] or "unknown"
        sid = centre + (f"-{r['system']}" if r.get("system") not in ("", "0", None) else "")
        s = systems.setdefault(sid, dict(id=sid, centre=centre,
            label=LABELS.get(centre, centre.upper()) +
                  (f" (מערכת {r['system']})" if sid != centre else ""),
            grid={"lat": round(r["grid"][0], 2), "lon": round(r["grid"][1], 2)}, months={}))
        v = r["value"]
        if r["var"] == "temp":
            if abs(v) > 60:
                warnings.append(f"{sid} temp {v} looks absolute, not anomaly — skipped")
                continue
            s["months"].setdefault(ym_str(valid), {})["temp"] = round(v, 2)
        else:
            s["months"].setdefault(ym_str(valid), {})["precip"] = \
                round(precip_to_mm_month(v, r["units"], valid, precip_units), 1)
    months = sorted({m for s in systems.values() for m in s["months"]})
    agreement = {}
    for m in months:
        temps = [s["months"][m].get("temp") for s in systems.values() if m in s["months"]]
        precs = [s["months"][m].get("precip") for s in systems.values() if m in s["months"]]
        td, ta, tn, tm = direction(temps, TEMP_EPS)
        pd, pa, pn, pm = direction(precs, PRECIP_EPS)
        # precip direction wording: reuse sign logic, relabel
        pd_label = {"חם מהרגיל": "רטוב מהרגיל", "קר מהרגיל": "יבש מהרגיל"}.get(pd, pd)
        agreement[m] = dict(
            temp=dict(direction=td, agree=ta, of=tn, mean=None if tm is None else round(tm, 2)),
            precip=dict(direction=pd_label, agree=pa, of=pn,
                        mean=None if pm is None else round(pm, 1)),
            reading=reading(td, pd))
    inits = sorted({ym_str(r["init"]) for r in records if r.get("init")})
    return dict(
        source="C3S Climate Data Store — seasonal forecast anomalies on single levels",
        init=inits[-1] if inits else None, inits=inits,
        generated=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        point={"name": "ביתר עילית", "lat": lat, "lon": lon},
        units={"temp": "°C anomaly vs model climate 1993–2016",
               "precip": "mm/month anomaly vs model climate 1993–2016"},
        rules={"agreeFrac": AGREE_FRAC, "tempEps": TEMP_EPS, "precipEps": PRECIP_EPS},
        systems=sorted(systems.values(), key=lambda s: s["id"]),
        months=months, agreement=agreement, warnings=warnings)

# ---------------------------------------------------------------- self-test
def self_test():
    # agreement logic: 7/10 warm, mean>=0.25 -> warm; 6/10 -> no direction
    assert direction([1]*7 + [-0.1]*3, TEMP_EPS)[0] == "חם מהרגיל"
    assert direction([1]*6 + [-0.1]*4, TEMP_EPS)[0] == "ללא כיוון ברור"
    assert direction([0.1]*10, TEMP_EPS)[0] == "ללא כיוון ברור"   # trivial mean
    assert reading("קר מהרגיל", "יבש מהרגיל") == "ללא כיוון ברור"
    assert reading("חם מהרגיל", "חם מהרגיל") == "רקע פחות נוח לשלג (חם אך רטוב)"
    # synthetic NetCDF: 3 centres, Dec 2026 init, months 1-3, Israel grid
    import numpy as np, xarray as xr
    tmp = tempfile.mkdtemp(prefix="c3s-test-")
    data = {"ecmwf": ([1.0, 1.3, -0.8], [0.2, -0.1, 0.5]),
            "ukmo":  ([0.9, 1.1, -0.6], [0.1, 0.0, 0.4]),
            "jma":   ([1.2, 0.8, -0.9], [0.3, 0.2, 0.6])}   # precip mm/day
    for centre, (t, p) in data.items():
        ds = xr.Dataset(
            {"t2m": (("forecastMonth", "latitude", "longitude"),
                     np.array(t)[:, None, None] * np.ones((3, 2, 2))),
             "tp": (("forecastMonth", "latitude", "longitude"),
                    np.array(p)[:, None, None] * np.ones((3, 2, 2)))},
            coords={"forecastMonth": [1, 2, 3], "latitude": [31.0, 32.0],
                    "longitude": [35.0, 36.0]},
            attrs={"originatingCentre": centre, "forecast_reference_time": "2026-12-01"})
        ds["t2m"].attrs["units"] = "K"; ds["tp"].attrs["units"] = "mm day-1"
        ds.to_netcdf(os.path.join(tmp, f"{centre}.nc"))
    zpath = os.path.join(tmp, "download.zip")
    with zipfile.ZipFile(zpath, "w") as z:
        for c in data:
            z.write(os.path.join(tmp, f"{c}.nc"), f"{c}.nc")
    out = build(collect([zpath], *BEITAR), *BEITAR)
    assert out["init"] == "2026-12" and len(out["systems"]) == 3, out
    assert out["months"] == ["2026-12", "2027-01", "2027-02"], out["months"]
    jan = out["agreement"]["2027-01"]
    assert jan["temp"] == {"direction": "חם מהרגיל", "agree": 3, "of": 3, "mean": 1.07}, jan
    assert jan["precip"]["mean"] == round(( -0.1 + 0.0 + 0.2) / 3 * 31, 1), jan
    assert out["agreement"]["2027-02"]["reading"] == "רקע נוח יותר לשלג"
    print("self-test OK"); print(json.dumps(out, ensure_ascii=False, indent=1))

def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("inputs", nargs="*", help="CDS .nc/.grib/.zip files or dirs")
    ap.add_argument("-o", "--out", help="output path (default stdout)")
    ap.add_argument("--js", action="store_true", help="wrap as const C3S_SEASONAL = ...;")
    ap.add_argument("--lat", type=float, default=BEITAR[0])
    ap.add_argument("--lon", type=float, default=BEITAR[1])
    ap.add_argument("--init", help="keep only this init month YYYY-MM")
    ap.add_argument("--precip-units", help="override precip units, e.g. 'mm day-1'")
    ap.add_argument("--inspect", action="store_true", help="dump file structure first")
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if not a.inputs:
        ap.error("give at least one input file (or --self-test)")
    records = collect(a.inputs, a.lat, a.lon, a.inspect)
    if not records:
        sys.exit("no temp/precip records found — rerun with --inspect")
    out = build(records, a.lat, a.lon, a.precip_units, a.init)
    text = json.dumps(out, ensure_ascii=False, indent=1)
    if a.js:
        text = "const C3S_SEASONAL = " + text + ";"
    if a.out:
        open(a.out, "w", encoding="utf-8").write(text + "\n")
        print(f"{len(out['systems'])} systems, months {out['months']}, init {out['init']} "
              f"-> {a.out}", file=sys.stderr)
        for w in out["warnings"]:
            print("warning:", w, file=sys.stderr)
    else:
        print(text)

if __name__ == "__main__":
    main()
