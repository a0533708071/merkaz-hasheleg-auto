#!/usr/bin/env python3
"""Automatic extraction of C3S seasonal ensemble-member fractions.

Input: CDS downloads in c3s/members/ (one file/zip per centre/system).
Preferred product: dataset `seasonal-postprocessed-single-levels`
("Seasonal forecast anomalies on single levels"), Product type >
Individual members (monthly anomaly per member vs the model's own
1993-2016 hindcast climate mean). Each member anomaly > 0 counts as
"above past mean", < 0 as "below" — exactly the old site's tables
(old/mm.mjs schema: per month/var {mean, above, below, members},
above/below are fractions 0-1; old/mm-ui.js shows round(above*100)%,
row label "name · model", header "% מעל", months as columns).

Also accepts raw monthly individual members (seasonal-monthly-single-levels,
Individual members > Monthly mean) together with a hindcast climate mean
file for the same centre/system: member value minus hcmean, then sign.

Output: JSON {init, systems:[{id,centre,members,months:{ym:{temp:{above,
below,aboveCount,belowCount,members,mean}, precip:{...}}}}]} and with
--merge-into index.html embeds members/memberMonths into C3S_SEASONAL.

Usage:
  .venv-c3s/bin/python process_c3s_members.py c3s/members --init 2026-12 -o members.json
  .venv-c3s/bin/python process_c3s_members.py c3s/members --init 2026-12 --merge-into index.html
  .venv-c3s/bin/python process_c3s_members.py --self-test
"""
import argparse, json, math, os, re, sys, tempfile, zipfile
from collections import defaultdict

BEITAR = (31.696, 35.116)
CENTRE_NAMES = {"ecmwf": "ecmwf", "ukmo": "ukmo", "metoffice": "ukmo",
                "meteo-france": "meteofrance", "meteofrance": "meteofrance",
                "dwd": "dwd", "cmcc": "cmcc", "ncep": "ncep", "jma": "jma",
                "eccc": "eccc", "canada": "eccc", "bom": "bom"}
CENTRE_STR = {"ecmf": "ecmwf", "egrr": "ukmo", "lfpw": "meteofrance",
              "edzw": "dwd", "cmcc": "cmcc", "cnmc": "cmcc", "kwbc": "ncep",
              "rjtd": "jma", "cwao": "eccc", "ammc": "bom"}
CENTRE_CODES = {98: "ecmwf", 74: "ukmo", 85: "meteofrance", 78: "dwd",
                102: "cmcc", 7: "ncep", 34: "jma", 54: "eccc", 2: "bom"}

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

def is_temp(name, attrs):
    s = (name + " " + " ".join(str(attrs.get(k, "")) for k in
         ("standard_name", "long_name", "units"))).lower()
    return any(k in s for k in ("t2m", "2t", "temperature", "temp")) and "precip" not in s

def is_precip(name, attrs):
    s = (name + " " + " ".join(str(attrs.get(k, "")) for k in
         ("standard_name", "long_name"))).lower()
    return any(k in s for k in ("tp", "precip", "rain", "prate")) and "temp" not in s

# Records: centre, system, fmonth, var, member (int or None for hcmean/em),
# value, product ('anomaly'|'raw'|'hcmean'), source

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

def read_netcdf(path, lat, lon):
    import xarray as xr
    out = []
    with xr.open_dataset(path) as ds:
        latn = next((c for c in ds.coords if c.lower() in ("latitude", "lat")), None)
        lonn = next((c for c in ds.coords if c.lower() in ("longitude", "lon")), None)
        centre = CENTRE_STR.get(str(ds.attrs.get("GRIB_centre", "")).lower()) or \
                 centre_key(ds.attrs.get("institution", "")) or \
                 centre_key(os.path.basename(path))
        for name in ds.data_vars:
            da = ds[name]
            var = "temp" if is_temp(name, da.attrs) else \
                  "precip" if is_precip(name, da.attrs) else None
            if not var or latn not in da.dims:
                continue
            dtype = str(da.attrs.get("GRIB_dataType", "") or "").lower()
            system = str(ds.attrs.get("system", "") or
                         da.attrs.get("GRIB_system", "") or "")
            da = bilinear(da, latn, lonn, lat, lon)
            mdim = next((d for d in da.dims if d.lower() in
                         ("number", "member", "ensemble", "realization")), None)
            fdim = next((d for d in da.dims if "forecast" in d.lower()
                         and "month" in d.lower()), None)
            if fdim is None:
                continue
            # drop size-1 dims (e.g. forecast_reference_time) so member
            # selections are scalars
            da = da.squeeze([d for d in da.dims
                             if da.sizes[d] == 1 and d not in (mdim, fdim)],
                            drop=True)
            # anomaly product: variable names carry anomaly (t2ma/tpratea etc.)
            anomaly = "anomal" in (name + str(da.attrs.get("long_name", ""))).lower() \
                      or name.lower().endswith("a")
            for fm in da[fdim].values:
                sel = da.sel({fdim: fm})
                if mdim and mdim in sel.dims and sel.sizes[mdim] > 1:
                    for mv in sel[mdim].values:
                        out.append(dict(centre=centre, system=system,
                                        fmonth=int(fm), var=var, member=int(mv),
                                        value=float(sel.sel({mdim: mv})),
                                        product="anomaly" if anomaly else "raw",
                                        source=os.path.basename(path)))
                else:
                    prod = "hcmean" if dtype in ("hcmean", "hc_mean") or \
                           "climate" in str(da.attrs.get("long_name", "")).lower() \
                           else "em"
                    out.append(dict(centre=centre, system=system,
                                    fmonth=int(fm), var=var, member=None,
                                    value=float(sel), product=prod,
                                    source=os.path.basename(path)))
    return out

def read_grib(path, lat, lon):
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
                sn, pid = str(g("shortName", "")), g("paramId")
                var = "temp" if sn in ("2t", "t2m") or pid == 167 else \
                      "precip" if sn in ("tp", "tprate") or pid in (228, 228228) else None
                if not var:
                    continue
                lats, lons, vals = (ec.codes_get_array(gid, "latitudes"),
                                    ec.codes_get_array(gid, "longitudes"),
                                    ec.codes_get_array(gid, "values"))
                i = min(range(len(vals)),
                        key=lambda j: (lats[j] - lat) ** 2 + (lons[j] - lon) ** 2)
                oc = g("originatingCentre")
                centre = CENTRE_CODES.get(oc) or CENTRE_STR.get(str(oc).lower()) \
                         or centre_key(os.path.basename(path))
                dtype = str(g("dataType", "") or "").lower()
                member = g("perturbationNumber")
                anomaly = dtype in ("anomaly", "em_anomaly") or \
                          "anomal" in str(g("name", "")).lower()
                out.append(dict(
                    centre=centre, system=str(g("systemNumber", "") or ""),
                    fmonth=g("forecastMonth"), var=var,
                    member=int(member) if member is not None and dtype not in
                           ("hcmean", "em") else None,
                    value=float(vals[i]),
                    product="hcmean" if dtype == "hcmean" else
                            "anomaly" if anomaly else
                            "raw" if member is not None else "em",
                    source=os.path.basename(path)))
            finally:
                ec.codes_release(gid)
    return out

def collect(inputs, lat, lon):
    records, tmp = [], tempfile.mkdtemp(prefix="c3s-members-")
    paths = []
    for inp in inputs:
        if os.path.isdir(inp):
            paths += [os.path.join(r, f) for r, _, fs in os.walk(inp) for f in fs]
        else:
            paths.append(inp)
    for p in paths:
        low = p.lower()
        # centre hint from filename (e.g. ecmwf-members.zip) survives unzip
        hint = centre_key(os.path.basename(p))
        if low.endswith(".zip"):
            sub = os.path.join(tmp, re.sub(r"\W", "_", os.path.basename(p)))
            os.makedirs(sub, exist_ok=True)
            with zipfile.ZipFile(p) as z:
                z.extractall(sub)
            recs = collect([sub], lat, lon)
            for r in recs:
                r["centre"] = r["centre"] or hint
            records += recs
        elif low.endswith((".nc", ".nc4", ".netcdf")):
            recs = read_netcdf(p, lat, lon)
            for r in recs:
                r["centre"] = r["centre"] or hint
            records += recs
        elif low.endswith((".grib", ".grb", ".grib2", ".grb2")) or \
                "." not in os.path.basename(p):
            recs = read_grib(p, lat, lon)
            for r in recs:
                r["centre"] = r["centre"] or hint
            records += recs
    return records

def summarize(records, init):
    """Old-site rule: above = member anomaly > 0, below = < 0 (exactly 0 in
    neither, as in old combine()); fractions over all members present."""
    groups = defaultdict(list)   # (centre, system, fmonth, var) -> [anomalies]
    hcmean = {}
    for r in records:
        if r["product"] == "hcmean":
            hcmean[(r["centre"], r["system"], r["fmonth"], r["var"])] = r["value"]
    for r in records:
        if r["member"] is None or r["fmonth"] is None:
            continue
        v = r["value"]
        if r["product"] == "raw":
            base = hcmean.get((r["centre"], r["system"], r["fmonth"], r["var"]))
            if base is None:      # try any system of same centre
                base = next((val for (c, s, fm, var), val in hcmean.items()
                             if c == r["centre"] and fm == r["fmonth"]
                             and var == r["var"]), None)
            if base is None:
                continue          # no past mean -> cannot judge, never guess
            v = v - base
        if v is None or (isinstance(v, float) and math.isnan(v)):
            continue
        groups[(r["centre"], r["system"], r["fmonth"], r["var"])].append(v)
    systems = {}
    for (centre, system, fm, var), vals in sorted(groups.items()):
        sid = f"{centre}-{system}" if system else centre
        s = systems.setdefault(sid, {"id": sid, "centre": centre,
                                     "system": system, "members": 0,
                                     "months": {}})
        ym = ym_str(add_months(init, fm - 1))
        n = len(vals)
        above = sum(1 for v in vals if v > 0)
        below = sum(1 for v in vals if v < 0)
        s["months"].setdefault(ym, {})[var] = {
            "above": round(above / n, 4), "below": round(below / n, 4),
            "aboveCount": above, "belowCount": below, "members": n,
            "mean": round(sum(vals) / n, 4)}
        s["members"] = max(s["members"], n)
    return {"init": ym_str(init),
            "systems": sorted(systems.values(), key=lambda s: s["id"])}

def merge_into_html(html_path, data):
    text = open(html_path, encoding="utf-8").read()
    m = re.search(r"const C3S_SEASONAL = (\{.*?\n\});", text, re.S)
    if not m:
        raise SystemExit("C3S_SEASONAL not found in " + html_path)
    seasonal = json.loads(m.group(1))
    by_id = {s["id"]: s for s in data["systems"]}
    by_centre = defaultdict(list)
    for s in data["systems"]:
        by_centre[s["centre"]].append(s)
    merged = []
    for sys_ in seasonal["systems"]:
        cand = by_id.get(sys_["id"])
        if cand is None and len(by_centre.get(sys_["centre"], [])) == 1:
            cand = by_centre[sys_["centre"]][0]
        if cand:
            sys_["members"] = cand["members"]
            sys_["memberMonths"] = cand["months"]
            merged.append(sys_["id"])
    seasonal["membersGenerated"] = data["init"]
    new = "const C3S_SEASONAL = " + json.dumps(seasonal, ensure_ascii=False,
                                                indent=1) + ";"
    open(html_path, "w", encoding="utf-8").write(
        text[:m.start()] + new + text[m.end():])
    return merged

def self_test():
    init = (2026, 12)
    recs = []
    # ECMWF-like: 4 members, temp anomalies + + + - ; precip + - 0 -
    for i, (t, p) in enumerate([(1.0, 2.0), (0.5, -1.0), (2.0, 0.0), (-0.1, -3.0)]):
        recs.append(dict(centre="ecmwf", system="51", fmonth=1, var="temp",
                         member=i, value=t, product="anomaly", source="t"))
        recs.append(dict(centre="ecmwf", system="51", fmonth=1, var="precip",
                         member=i, value=p, product="anomaly", source="t"))
    # raw + hcmean: members 10, 12 vs past mean 11 -> one below, one above
    recs.append(dict(centre="dwd", system="22", fmonth=2, var="temp",
                     member=None, value=11.0, product="hcmean", source="t"))
    for i, v in enumerate([10.0, 12.0]):
        recs.append(dict(centre="dwd", system="22", fmonth=2, var="temp",
                         member=i, value=v, product="raw", source="t"))
    out = summarize(recs, init)
    e = out["systems"][1] if out["systems"][0]["id"] == "dwd-22" else out["systems"][0]
    d = out["systems"][0] if out["systems"][0]["id"] == "dwd-22" else out["systems"][1]
    assert e["members"] == 4
    assert e["months"]["2026-12"]["temp"]["above"] == 0.75
    assert e["months"]["2026-12"]["temp"]["below"] == 0.25
    assert e["months"]["2026-12"]["precip"]["aboveCount"] == 1
    assert e["months"]["2026-12"]["precip"]["belowCount"] == 2  # 0 in neither
    assert d["months"]["2027-01"]["temp"]["above"] == 0.5
    print("self-test OK:", json.dumps(out, ensure_ascii=False))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("inputs", nargs="*")
    ap.add_argument("--init", help="init month YYYY-MM, e.g. 2026-12")
    ap.add_argument("-o", "--out")
    ap.add_argument("--merge-into", help="index.html to embed members into")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        self_test()
        return
    if not args.inputs or not args.init:
        ap.error("inputs and --init are required")
    init = tuple(int(x) for x in args.init.split("-"))
    records = collect(args.inputs, *BEITAR)
    data = summarize(records, init)
    if not data["systems"]:
        raise SystemExit("no member records found — check product type "
                         "(Individual members) and files")
    for s in data["systems"]:
        print(s["id"], "members:", s["members"],
              "months:", sorted(s["months"]))
    if args.out:
        json.dump(data, open(args.out, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
    if args.merge_into:
        print("merged into", args.merge_into, ":", merge_into_html(args.merge_into, data))
    if not args.out and not args.merge_into:
        print(json.dumps(data, ensure_ascii=False, indent=1))

if __name__ == "__main__":
    main()
