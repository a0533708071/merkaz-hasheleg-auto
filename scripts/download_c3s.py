#!/usr/bin/env python3
"""Download one monthly C3S seasonal cycle from the CDS API.

Two requests per system (20 total), submitted strictly one at a time so the
CDS pending-request cap (3) is never approached:
  * ensemble mean + hindcast climate mean
    (dataset seasonal-monthly-single-levels) -> data/mean/<name>.zip
  * individual-member anomalies
    (dataset seasonal-postprocessed-single-levels) -> data/members/<name>.zip

The CDS key comes only from the CDS_API_KEY environment variable
(a GitHub Actions secret). Nothing secret is stored in this repo.

Usage:
  python scripts/download_c3s.py --init 2027-01 --dry-run   # print requests
  CDS_API_KEY=... python scripts/download_c3s.py --init 2027-01
"""
import argparse, json, os, sys

# (file name, CDS originating_centre, system, expected members in Dec 2026)
SYSTEMS = [
    ("ecmwf",        "ecmwf",        "51",  51),
    ("ukmo",         "ukmo",         "610", 60),
    ("meteo-france", "meteo_france", "9",   51),
    ("dwd",          "dwd",          "22",  50),
    ("cmcc",         "cmcc",         "4",   50),
    ("ncep",         "ncep",         "2",   120),
    ("jma",          "jma",          "4",   150),
    ("eccc-4",       "eccc",         "4",   20),
    ("eccc-5",       "eccc",         "5",   20),
    ("bom",          "bom",          "2",   121),
]
AREA = [33, 34, 29, 37]  # North, West, South, East (Israel), as before
LEADTIMES = ["1", "2", "3", "4", "5", "6"]


def requests_for(init):
    """Yield (kind, filename, dataset, request dict) for one init month."""
    year, month = init.split("-")
    for name, centre, system, _members in SYSTEMS:
        yield (
            "mean", f"{name}.zip", "seasonal-monthly-single-levels",
            {
                "originating_centre": centre,
                "system": system,
                "variable": ["2m_temperature", "total_precipitation"],
                "product_type": ["ensemble_mean", "hindcast_climate_mean"],
                "year": [year],
                "month": [month],
                "leadtime_month": LEADTIMES,
                "area": AREA,
                "data_format": "netcdf",
            },
        )
        yield (
            "members", f"{name}-members.zip",
            "seasonal-postprocessed-single-levels",
            {
                "originating_centre": centre,
                "system": system,
                "variable": ["2m_temperature_anomaly",
                             "total_precipitation_anomalous_rate_of_accumulation"],
                "product_type": ["individual_members"],
                "year": [year],
                "month": [month],
                "leadtime_month": LEADTIMES,
                "area": AREA,
                "data_format": "netcdf",
            },
        )


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--init", required=True, help="init month YYYY-MM")
    ap.add_argument("--out", default="data", help="output directory")
    ap.add_argument("--dry-run", action="store_true",
                    help="print the CDS requests, send nothing")
    a = ap.parse_args()

    reqs = list(requests_for(a.init))
    if a.dry_run:
        for kind, fname, dataset, req in reqs:
            print(f"# {kind} -> {a.out}/{kind}/{fname}")
            print(dataset, json.dumps(req, ensure_ascii=False))
        print(f"# {len(reqs)} requests total, submitted one at a time")
        return 0

    key = os.environ.get("CDS_API_KEY", "").strip()
    if not key:
        sys.exit("CDS_API_KEY is not set (GitHub secret missing) — not downloading")
    import cdsapi
    client = cdsapi.Client(
        url=os.environ.get("CDS_API_URL",
                           "https://cds.climate.copernicus.eu/api"),
        key=key)
    failed = []
    for kind, fname, dataset, req in reqs:
        dest_dir = os.path.join(a.out, kind)
        os.makedirs(dest_dir, exist_ok=True)
        dest = os.path.join(dest_dir, fname)
        if os.path.exists(dest) and os.path.getsize(dest) > 0:
            print(f"skip (already downloaded): {dest}", flush=True)
            continue
        print(f"requesting {dataset} {req['originating_centre']} "
              f"system {req['system']} ({kind}) -> {dest}", flush=True)
        try:
            client.retrieve(dataset, req, dest)
        except Exception as e:  # keep going; completeness check decides later
            failed.append(f"{kind}/{fname}: {e}")
            print(f"FAILED {kind}/{fname}: {e}", file=sys.stderr, flush=True)
            if os.path.exists(dest):
                os.remove(dest)
    if failed:
        print(f"{len(failed)} of {len(reqs)} requests failed:",
              file=sys.stderr)
        for f in failed:
            print(" -", f, file=sys.stderr)
        return 1
    print(f"all {len(reqs)} downloads complete for init {a.init}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
