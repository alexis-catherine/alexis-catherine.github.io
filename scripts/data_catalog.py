#!/usr/bin/env python3
"""Build the searchable data catalog on the Data packages page.

    python3 scripts/data_catalog.py            # fetch from GBIF, ORCID and DataCite, then render
    python3 scripts/data_catalog.py --render   # only rebuild the page from saved data

Datasets come from three places, merged by DOI and title:
  - GBIF: every dataset tracked by the data reuse tracker (data/gbif_impact.json,
    i.e. everything published through CEHL and Mohonk), with descriptions and
    dates from the GBIF API.
  - ORCID: every work of type "data set" on Alexis's ORCID record, with
    details from GBIF (GBIF DOIs) or DataCite (EDI and other DOIs).
  - data/cv.yml: anything in the `datasets` list that neither source has.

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
ORCID = "0000-0002-7260-0131"


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def fetch_url(url, accept=None):
    req = urllib.request.Request(url, headers={**UA, **({"Accept": accept} if accept else {})})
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


REPOS = {"10.15468": "GBIF", "10.6073": "EDI", "10.5281": "Zenodo", "10.5061": "Dryad",
         "10.6084": "figshare", "10.7910": "Dataverse"}


def repo_of(doi, publisher=""):
    prefix = norm_doi(doi).split("/")[0]
    return REPOS.get(prefix) or (publisher.split()[0] if publisher else "Other")


def orcid_datasets(orcid):
    """Data sets listed on the ORCID record: title, year, DOI or link."""
    raw = fetch_url(f"https://pub.orcid.org/v3.0/{orcid}/works", accept="application/json")
    if not raw:
        return None
    out = []
    for g in json.loads(raw).get("group", []):
        s = (g.get("work-summary") or [{}])[0]
        if s.get("type") not in ("data-set", "DATA_SET"):
            continue
        ids = (g.get("external-ids") or {}).get("external-id", []) + \
              ((s.get("external-ids") or {}).get("external-id", []))
        doi = next((norm_doi(i.get("external-id-value")) for i in ids
                    if i.get("external-id-type") == "doi"), None)
        url = (s.get("url") or {}).get("value") or next(
            (i.get("external-id-value") for i in ids if i.get("external-id-type") == "uri"), None)
        out.append({
            "title": plain(((s.get("title") or {}).get("title") or {}).get("value", "")),
            "year": year_of(((s.get("publication-date") or {}).get("year") or {}).get("value")),
            "doi": doi, "url": url,
        })
    return out


def doi_details(doi):
    """Description, dates and publisher for a dataset DOI (GBIF API for GBIF, else DataCite)."""
    if doi.startswith("10.15468/"):
        raw = fetch_url(f"https://api.gbif.org/v1/dataset/doi/{doi}")
        results = (json.loads(raw).get("results") if raw else None) or []
        if results:
            key = results[0]["key"]
            _, det = gbif_details(key)
            occ = fetch_url(f"https://api.gbif.org/v1/occurrence/search?datasetKey={key}&limit=0")
            det["records"] = json.loads(occ).get("count") if occ else None
            det["gbif_key"] = key
            det["publisher_name"] = ""
            org = results[0].get("publishingOrganizationKey")
            if org:
                o = fetch_url(f"https://api.gbif.org/v1/organization/{org}")
                det["publisher_name"] = json.loads(o).get("title", "") if o else ""
            return doi, det
    raw = fetch_url(f"https://api.datacite.org/dois/{doi}")
    if not raw:
        return doi, {}
    a = json.loads(raw).get("data", {}).get("attributes", {})
    desc = next((d.get("description") for d in a.get("descriptions") or []
                 if d.get("descriptionType") == "Abstract" and d.get("description")), "")
    dates = {d.get("dateType"): d.get("date") for d in a.get("dates") or []}
    start = end = None
    cov = dates.get("Collected") or dates.get("Coverage") or ""
    if "/" in cov:
        start, end = (year_of(x) for x in cov.split("/", 1))
    return doi, {
        "title": plain(((a.get("titles") or [{}])[0]).get("title", "")),
        "description": plain(desc),
        "published": a.get("publicationYear"),
        "start": start, "end": end,
        "publisher_name": a.get("publisher") if isinstance(a.get("publisher"), str)
                          else (a.get("publisher") or {}).get("name", ""),
    }


def fetch(old):
    impact = json.loads(IMPACT.read_text())
    keys = [d["key"] for d in impact["datasets"]]
    with ThreadPoolExecutor(8) as pool:
        details = dict(pool.map(gbif_details, keys))
    log(f"GBIF: {sum(bool(v) for v in details.values())}/{len(keys)} datasets")

    orcid = yaml.safe_load(CV.read_text()).get("orcid") or ORCID
    works = orcid_datasets(orcid)
    if works is None:
        log("ORCID request failed; keeping last run's list")
        works = old.get("orcid", [])
    else:
        tracked = {norm_doi(d.get("doi")) for d in impact["datasets"]}
        works = [w for w in works if not (w["doi"] and (w["doi"] in tracked or "/dl." in w["doi"]))]
        with ThreadPoolExecutor(8) as pool:
            extra = dict(pool.map(doi_details, [w["doi"] for w in works if w["doi"]]))
        for w in works:
            w.update(extra.get(w["doi"], {}) if w["doi"] else {})
        # A DOI that neither GBIF nor DataCite knows is a paper filed as a data
        # set on ORCID (e.g. a journal article), not a data package.
        works = [w for w in works if not w["doi"] or extra.get(w["doi"])]
    log(f"ORCID: {len(works)} more datasets")
    return {"updated": dt.date.today().isoformat(), "gbif": details, "orcid": works}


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
    if any(k in t for k in ("frenchman bay", "community environmental health", "anecdata",
                            "private well", "arsenic", "pfas")):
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
    # Other datasets on the ORCID record (EDI, GBIF datasets from other publishers, ...).
    seen = {norm_doi(x.get("doi")) for x in entries} | {x["title"].lower() for x in entries}
    for w in data.get("orcid", []):
        title = w.get("title") or "Untitled dataset"
        if (w.get("doi") and norm_doi(w["doi"]) in seen) or title.lower() in seen:
            continue
        pub = w.get("publisher_name") or ""
        entries.append({
            "repo": repo_of(w["doi"], pub) if w.get("doi") else "Other",
            "program": program_of(title, "CEHL" if "Community Environmental Health" in pub
                                  else "Mohonk" if "Mohonk" in pub else None),
            "title": re.sub(r"\s*-\s*Powered by Anecdata\.org\s*$", "", title),
            "url": f"https://doi.org/{w['doi']}" if w.get("doi") else w.get("url"),
            "doi": w.get("doi"),
            "description": w.get("description", ""),
            "published": w.get("published") or w.get("year"),
            "start": w.get("start"), "end": w.get("end"),
            "records": w.get("records"),
        })
        seen |= {norm_doi(w.get("doi")), title.lower()}

    # Anything on the CV's Data Packages list that ORCID doesn't have.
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


PROGRAM_NAMES = {"CEHL": "Community Environmental Health Laboratory", "Mohonk": "Mohonk Preserve", "Other": "Other"}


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
    all_repos = sorted({r for x in entries for r in x["repo"].split()})
    repos = [r for r in ("GBIF", "EDI") if r in all_repos] + [r for r in all_repos if r not in ("GBIF", "EDI")]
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
    out = (f"*{len(entries)} datasets ({counts}). From GBIF, ORCID and DataCite, updated {updated}.*\n\n"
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
        data = fetch(old)
        DATA.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    render(data)


if __name__ == "__main__":
    main()
