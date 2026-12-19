#!/usr/bin/env python3
"""Completeness check for the embedded C3S_SEASONAL block in index.html.

Complete means: the expected init month, all 10 systems, 6 forecast months
per system, and a member table (% above) for every system and month.
Used before publishing (a partial cycle must never go live) and after
publishing (live page must show the new init).

Usage: python scripts/verify.py site/index.html [--init 2027-01]
       python scripts/verify.py --url https://merkaz-hasheleg.pages.dev/ --init 2027-01
Exit code 0 = complete, 1 = incomplete / mismatch.
"""
import argparse, json, re, sys, urllib.request

EXPECTED_IDS = {"ecmwf-51", "ukmo-610", "meteofrance-9", "dwd-22", "cmcc-4",
                "ncep-2", "jma-4", "eccc-4", "eccc-5", "bom-2"}


def parse_seasonal(html):
    m = re.search(r"const C3S_SEASONAL = (\{.*?\n\});", html, re.S)
    if not m:
        raise ValueError("C3S_SEASONAL block not found")
    return json.loads(m.group(1))


def check(data, init=None):
    problems = []
    if init and data.get("init") != init:
        problems.append(f"init is {data.get('init')}, expected {init}")
    ids = {s["id"] for s in data.get("systems", [])}
    if ids != EXPECTED_IDS:
        problems.append(f"systems {sorted(ids)} != expected "
                        f"{sorted(EXPECTED_IDS)}")
    months = data.get("months", [])
    if len(months) != 6:
        problems.append(f"expected 6 forecast months, got {months}")
    for s in data.get("systems", []):
        for ym in months:
            cell = s.get("months", {}).get(ym, {})
            if cell.get("temp") is None or cell.get("precip") is None:
                problems.append(f"{s['id']} {ym}: missing mean anomaly")
            mm = s.get("memberMonths", {}).get(ym, {})
            for var in ("temp", "precip"):
                v = mm.get(var, {})
                if not v.get("members") or v.get("above") is None:
                    problems.append(f"{s['id']} {ym} {var}: "
                                    "missing member table")
        if not s.get("members"):
            problems.append(f"{s['id']}: no member count")
    if data.get("warnings"):
        problems.append(f"processor warnings: {data['warnings']}")
    return problems


def summary(data):
    lines = [f"init {data.get('init')}, months {data.get('months')}"]
    for s in sorted(data.get("systems", []), key=lambda x: x["id"]):
        lines.append(f"  {s['id']}: {s.get('members')} members, "
                     f"{len(s.get('memberMonths', {}))} member months")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("path", nargs="?", help="index.html to check")
    ap.add_argument("--url", help="fetch the page from this URL instead")
    ap.add_argument("--init", help="expected init month YYYY-MM")
    a = ap.parse_args()
    if a.url:
        req = urllib.request.Request(a.url, headers={"User-Agent": "c3s-verify"})
        html = urllib.request.urlopen(req, timeout=30).read().decode("utf-8")
    elif a.path:
        html = open(a.path, encoding="utf-8").read()
    else:
        ap.error("give a path or --url")
    data = parse_seasonal(html)
    print(summary(data))
    problems = check(data, a.init)
    if problems:
        print("INCOMPLETE:", file=sys.stderr)
        for p in problems:
            print(" -", p, file=sys.stderr)
        return 1
    print("complete: 10/10 systems with member tables")
    return 0


if __name__ == "__main__":
    sys.exit(main())
