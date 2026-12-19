#!/usr/bin/env python3
"""One full independent monthly update of מרכז השלג, without Muse.

Steps:
  1. Read the live site. If it already shows this month's init complete
     (10/10 systems + member tables), exit quietly — nothing to do.
  2. Download the new cycle from CDS (scripts/download_c3s.py).
  3. Process ensemble means + member tables with the existing processors
     and embed them into a copy of the *live* index.html, so any other
     site edit made outside this repo is preserved.
  4. Verify completeness. A partial cycle is never published.
  5. Publish site/ (index.html + og.png) to Cloudflare Pages with wrangler
     (CLOUDFLARE_API_TOKEN / CLOUDFLARE_ACCOUNT_ID from secrets).
  6. Verify the live page now shows the new init complete.

Exit codes: 0 = updated or already current; 1 = failed/incomplete
(the next scheduled run on the 17th/20th retries; nothing partial goes live).

Local test without keys (reprocess existing downloads, no publish):
  python scripts/update.py --init 2026-12 --data-dir ../merkaz-hasheleg/c3s \
      --skip-download --skip-publish --base site/index.html --out-dir /tmp/out
"""
import argparse, os, re, shutil, subprocess, sys, urllib.request
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from verify import parse_seasonal, check, summary  # noqa: E402

LIVE_URL = "https://merkaz-hasheleg.pages.dev/"
PAGES_PROJECT = "merkaz-hasheleg"


def run(cmd, **kw):
    print("+", " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=True, **kw)


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "c3s-update"})
    return urllib.request.urlopen(req, timeout=60).read()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--init", help="init month YYYY-MM (default: this month)")
    ap.add_argument("--force", action="store_true",
                    help="update even if the live site is already current")
    ap.add_argument("--skip-download", action="store_true")
    ap.add_argument("--skip-publish", action="store_true")
    ap.add_argument("--data-dir", default=os.path.join(ROOT, "data"),
                    help="downloads root with mean/ and members/ subdirs "
                         "(or a legacy c3s/ dir with zips + members/)")
    ap.add_argument("--base", help="base index.html (default: fetch live)")
    ap.add_argument("--out-dir", default=os.path.join(ROOT, "site"),
                    help="where the built site goes")
    a = ap.parse_args()
    init = a.init or date.today().strftime("%Y-%m")
    py = sys.executable

    # 1. current live state -------------------------------------------------
    if a.base:
        html = open(a.base, encoding="utf-8").read()
    else:
        html = fetch(LIVE_URL).decode("utf-8")
    current = parse_seasonal(html)
    print("live now:\n" + summary(current))
    if not a.force and current.get("init") == init \
            and not check(current, init):
        print(f"already current ({init} complete) — nothing to do")
        return 0

    # 2. download -----------------------------------------------------------
    if not a.skip_download:
        r = subprocess.run([py, os.path.join(HERE, "download_c3s.py"),
                            "--init", init, "--out", a.data_dir])
        if r.returncode != 0:
            print("download incomplete — not publishing; "
                  "next scheduled run retries", file=sys.stderr)
            return 1

    mean_dir = os.path.join(a.data_dir, "mean")
    if os.path.isdir(mean_dir):
        mean_inputs = [mean_dir]
    else:  # legacy layout: mean zips beside members/ — pass zips only,
        # so member files are not fed to the ensemble-mean processor
        import glob
        mean_inputs = sorted(glob.glob(os.path.join(a.data_dir, "*.zip")))
    members_dir = os.path.join(a.data_dir, "members")

    # 3. process + embed ----------------------------------------------------
    work = os.path.join(ROOT, "build")
    os.makedirs(work, exist_ok=True)
    seasonal_js = os.path.join(work, "c3s.js")
    run([py, os.path.join(HERE, "process_c3s.py")] + mean_inputs +
        ["--init", init, "--js", "-o", seasonal_js])
    new_block = open(seasonal_js, encoding="utf-8").read().strip()
    html_new, n = re.subn(r"const C3S_SEASONAL = \{.*?\n\};",
                          lambda _m: new_block, html, count=1, flags=re.S)
    if n != 1:
        print("could not replace C3S_SEASONAL block", file=sys.stderr)
        return 1
    os.makedirs(a.out_dir, exist_ok=True)
    out_html = os.path.join(a.out_dir, "index.html")
    open(out_html, "w", encoding="utf-8").write(html_new)
    run([py, os.path.join(HERE, "process_c3s_members.py"), members_dir,
         "--init", init, "--merge-into", out_html])
    og_src = os.path.join(ROOT, "site", "og.png")
    og_dst = os.path.join(a.out_dir, "og.png")
    if os.path.abspath(og_src) != os.path.abspath(og_dst):
        shutil.copyfile(og_src, og_dst)

    # 4. verify before publishing -------------------------------------------
    built = parse_seasonal(open(out_html, encoding="utf-8").read())
    print("built:\n" + summary(built))
    problems = check(built, init)
    if problems:
        print("INCOMPLETE — not publishing:", file=sys.stderr)
        for p in problems:
            print(" -", p, file=sys.stderr)
        return 1

    # 5. publish --------------------------------------------------------------
    if a.skip_publish:
        print(f"skip-publish: built site in {a.out_dir}")
        return 0
    for var in ("CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID"):
        if not os.environ.get(var):
            print(f"{var} is not set (GitHub secret missing) — "
                  "built but not published", file=sys.stderr)
            return 1
    run(["npx", "--yes", "wrangler@4", "pages", "deploy", a.out_dir,
         "--project-name", PAGES_PROJECT, "--branch", "main",
         "--commit-dirty=true"])

    # 6. verify live ----------------------------------------------------------
    live = parse_seasonal(fetch(LIVE_URL).decode("utf-8"))
    problems = check(live, init)
    if problems:
        print("published but live check failed:", problems, file=sys.stderr)
        return 1
    print(f"live site updated to init {init}, 10/10 systems complete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
