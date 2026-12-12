#!/usr/bin/env python3
"""Build the searchable data catalog on the Data packages page.

    python3 scripts/data_catalog.py            # fetch details from GBIF, then render
    python3 scripts/data_catalog.py --render   # only rebuild the page from saved data

Datasets come from two places:
  - GBIF: every dataset tracked by the data reuse tracker (data/gbif_impact.json,
    i.e. everything published through CEHL and Mohonk), with descriptions and
    dates from the GBIF API.
  - data/cv.yml: the EDI packages (and any other GBIF dataset) in the CV's
    Data Packages section. EDI's search API turns away GitHub's servers, so
    add new EDI packages to the CV.

Saved data: data/data_catalog.json. Page content: _generated/catalog.md.
Runs monthly with the data reuse update (.github/workflows/data-impact.yml).
"""

import datetime as dt
import html
import json
import re
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
IMPACT = ROOT / "data" / "gbif_impact.json"
CV = ROOT / "data" / "cv.yml"
DATA = ROOT / "data" / "data_catalog.json"
OUT = ROOT / "_generated" / "catalog.md"
UA = {"User-Agent": "personal-site-data-catalog/1.0"}


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def fetch_url(url):
    req = urllib.request.Request(url, headers=UA)
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404 or attempt == 3:
                log(f"HTTP {e.code} for {url}")
                return None
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == 3:
                log(f"{e} for {url}")
                return None


def plain(text):
    """Strip HTML tags and collapse whitespace."""
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def year_of(value):
    m = re.match(r"(\d{4})", value or "")
    return int(m.group(1)) if m else None


# --------------------------------------------------------------------------
# Fetching
# --------------------------------------------------------------------------

def gbif_details(key):
    raw = fetch_url(f"https://api.gbif.org/v1/dataset/{key}")
    if not raw:
        return key, {}
    d = json.loads(raw)
    starts, ends = [], []
    for t in d.get("temporalCoverages") or []:
        for k, dest in (("start", starts), ("end", ends), ("date", starts), ("date", ends)):
            y = year_of(t.get(k))
            if y:
                dest.append(y)
    keywords = sorted({k for c in d.get("keywordCollections") or [] for k in c.get("keywords") or []
                       if k and len(k) < 40})
    return key, {
        "description": plain(d.get("description")),
        "type": (d.get("type") or "").replace("_", " ").lower(),
        "published": year_of(d.get("pubDate") or d.get("created")),
        "start": min(starts) if starts else None,
        "end": max(ends) if ends else None,
        "keywords": keywords[:12],
    }


def fetch():
    impact = json.loads(IMPACT.read_text())
    keys = [d["key"] for d in impact["datasets"]]
    with ThreadPoolExecutor(8) as pool:
        details = dict(pool.map(gbif_details, keys))
    log(f"GBIF: {sum(bool(v) for v in details.values())}/{len(keys)} datasets")

    return {"updated": dt.date.today().isoformat(), "gbif": details}


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

e = html.escape


def program_of(title, publisher=None):
    if publisher in ("CEHL", "Mohonk"):
        return publisher
    t = title.lower()
    if "mohonk" in t or "shawangunk" in t:
        return "Mohonk"
    if "frenchman bay" in t or "community environmental health" in t or "anecdata" in t:
        return "CEHL"
    return "Other"


def norm_doi(doi):
    return (doi or "").lower().removeprefix("https://doi.org/").removeprefix("doi:").strip()


def build_entries(data):
    impact = json.loads(IMPACT.read_text())
    entries = []
    for d in impact["datasets"]:
        det = data["gbif"].get(d["key"], {})
        # Some datasets are published on EDI and mirrored to GBIF under EDI's DOI.
        both = "10.6073/pasta" in (d.get("doi") or "")
        entries.append({
            "repo": "GBIF EDI" if both else "GBIF",
            "program": program_of(d["title"], d["publisher"]),
            "title": re.sub(r"\s*-\s*Powered by Anecdata\.org\s*$", "", d["title"]),
            "url": f"https://doi.org/{d['doi']}" if d.get("doi") else f"https://www.gbif.org/dataset/{d['key']}",
            "doi": d.get("doi"),
            "description": det.get("description", ""),
            "published": det.get("published"),
            "start": det.get("start"), "end": det.get("end"),
            "records": d.get("records"),
            "kind": det.get("type", ""),
        })
    # EDI packages, and any GBIF dataset not published through CEHL or Mohonk,
    # come from the Data Packages section of the CV.
    seen = {norm_doi(x.get("doi")) for x in entries} | {x["title"].lower() for x in entries}
    cv = yaml.safe_load(CV.read_text())
    for x in cv.get("datasets", []):
        if x["repo"] not in ("GBIF", "EDI") or "/dl." in (x.get("doi") or ""):
            continue          # skip GBIF download DOIs; they aren't datasets
        if norm_doi(x.get("doi")) in seen or x["title"].lower() in seen:
            continue
        entries.append({
            "repo": x["repo"], "program": program_of(x["title"]), "title": x["title"],
            "url": f"https://doi.org/{x['doi']}" if x.get("doi") else None, "doi": x.get("doi"),
            "description": "", "published": x.get("year"), "start": None, "end": None,
        })
    order = {"Mohonk": 0, "CEHL": 1, "Other": 2}
    entries.sort(key=lambda x: (order[x["program"]], x["title"].lower()))
    return entries


PROGRAM_NAMES = {"CEHL": "Community Environmental Health Lab", "Mohonk": "Mohonk Preserve", "Other": "Other"}


def card(x):
    years = ""
    if x.get("start") and x.get("end") and x["start"] != x["end"]:
        years = f"{x['start']}–{x['end']}"
    elif x.get("start") or x.get("end"):
        years = str(x.get("start") or x.get("end"))
    meta = [" ".join(f'<span class="cat-badge">{r}</span>' for r in x["repo"].split()),
            e(PROGRAM_NAMES[x["program"]])]
    if years:
        meta.append(f"Covers {years}")
    if x.get("records"):
        meta.append(f"{x['records']:,} records")
    if x.get("published"):
        meta.append(f"Published {x['published']}")
    title = e(x["title"])
    title = f'<a href="{e(x["url"])}">{title}</a>' if x.get("url") else title
    desc = x.get("description") or ""
    body = ""
    if desc:
        if len(desc) > 260:
            cut = desc[:260].rsplit(" ", 1)[0]
            body = (f'<details class="cat-desc"><summary>{e(cut)}… <span class="more">more</span></summary>'
                    f"<p>{e(desc)}</p></details>")
        else:
            body = f'<p class="cat-desc">{e(desc)}</p>'
    search = e(" ".join([x["title"], desc, x["repo"], x["program"], years]).lower(), quote=True)
    return (f'<li class="cat-item" data-repo="{x["repo"]}" data-program="{x["program"]}" '
            f'data-search="{search}"><div class="cat-title">{title}</div>'
            f'<div class="cat-meta">{" · ".join(meta)}</div>{body}</li>')


SCRIPT = """<script>
(function () {
  var q = document.getElementById('cat-q'), repo = document.getElementById('cat-repo'),
      prog = document.getElementById('cat-program'), count = document.getElementById('cat-count'),
      items = document.querySelectorAll('.cat-item');
  function update() {
    var words = q.value.toLowerCase().split(/\\s+/).filter(Boolean), n = 0;
    items.forEach(function (li) {
      var ok = (!repo.value || li.dataset.repo.split(' ').indexOf(repo.value) !== -1) &&
               (!prog.value || li.dataset.program === prog.value) &&
               words.every(function (w) { return li.dataset.search.indexOf(w) !== -1; });
      li.hidden = !ok; if (ok) n++;
    });
    count.textContent = 'Showing ' + n + ' of ' + items.length + ' datasets';
  }
  [q, repo, prog].forEach(function (el) { el.addEventListener('input', update); });
  update();
})();
</script>"""


def render(data):
    entries = build_entries(data)
    programs = [p for p in ("Mohonk", "CEHL", "Other") if any(x["program"] == p for x in entries)]
    repos = [r for r in ("GBIF", "EDI") if any(r in x["repo"].split() for x in entries)]
    controls = (
        '<div class="cat-controls" role="search">'
        '<label class="visually-hidden" for="cat-q">Search datasets</label>'
        '<input id="cat-q" type="search" class="form-control" placeholder="Search titles and descriptions">'
        '<label class="visually-hidden" for="cat-repo">Repository</label>'
        '<select id="cat-repo" class="form-select"><option value="">All repositories</option>'
        + "".join(f'<option value="{r}">{r}</option>' for r in repos) + "</select>"
        '<label class="visually-hidden" for="cat-program">Program</label>'
        '<select id="cat-program" class="form-select"><option value="">All programs</option>'
        + "".join(f'<option value="{p}">{e(PROGRAM_NAMES[p])}</option>' for p in programs) + "</select>"
        '</div><p id="cat-count" class="cat-count" aria-live="polite"></p>')
    listing = '<ul class="cat-list">' + "".join(card(x) for x in entries) + "</ul>"
    updated = dt.date.fromisoformat(data["updated"]).strftime("%B %-d, %Y")
    counts = ", ".join(f"{sum(r in x['repo'].split() for x in entries)} on {r}" for r in repos)
    out = (f"*{len(entries)} datasets ({counts}). Details from GBIF, updated {updated}.*\n\n"
           "```{=html}\n" + controls + listing + SCRIPT + "\n```\n")
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(out)


def main():
    old = json.loads(DATA.read_text()) if DATA.exists() else {}
    if "--render" in sys.argv:
        if not old:
            sys.exit("No saved data yet; run without --render first.")
        data = old
    else:
        data = fetch()
        DATA.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    render(data)


if __name__ == "__main__":
    main()
