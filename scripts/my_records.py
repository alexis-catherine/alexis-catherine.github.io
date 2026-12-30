#!/usr/bin/env python3
"""Summarize Alexis's own iNaturalist and eBird records on GBIF, and estimate
which publications used them.

    python3 scripts/my_records.py            # fetch from the GBIF API, then render
    python3 scripts/my_records.py --render   # only rebuild the page from saved data

Settings: data/my_records.yml. Saved data: data/my_records.json.
Page content: _generated/my-records.md (included by my-records.qmd).

How the usage estimate works
----------------------------
GBIF's literature tracker lists the papers that cite the iNaturalist and eBird
datasets, and the GBIF downloads each paper cites. GBIF keeps the search
filter ("predicate") behind every download permanently. For each download,
this script re-runs that filter with three filters added: the account
(observer or identifier), the platform's dataset, and "event date on or
before the day of the download". The count is an estimate of how many of the
account's records were in that download. It runs slightly high, because
observations uploaded after the download with older dates slip in (about 15%
high in one check against a real download).

A download's filter never changes, so results are cached per download in the
JSON; the monthly run only checks newly cited downloads.

The run is a monthly GitHub Action (.github/workflows/data-impact.yml).
"""

import datetime as dt
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gbif_impact as gi  # noqa: E402  (shared chart and table helpers)

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "data" / "my_records.yml"
DATA = ROOT / "data" / "my_records.json"
OUT = ROOT / "_generated" / "my-records.md"
API = "https://api.gbif.org/v1"
UA = "personal-site-my-records/1.0"
VERBOSE = bool(os.environ.get("GBIF_VERBOSE"))
e = html.escape
log = gi.log


# --------------------------------------------------------------------------
# Fetching
# --------------------------------------------------------------------------

def request(path, body=None, **params):
    url = f"{API}/{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
    data = json.dumps(body).encode() if body is not None else None
    headers = {"User-Agent": UA}
    if data:
        headers["Content-Type"] = "application/json"
    if VERBOSE:
        log(f"{'POST' if data else 'GET'} {url}")
    for attempt in range(6):
        try:
            req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.load(r)
        except urllib.error.HTTPError as err:
            if err.code in (400, 404):
                return None
            if attempt == 5:
                raise
            log(f"HTTP {err.code} for {url}, retrying")
        except (urllib.error.URLError, TimeoutError) as err:
            if attempt == 5:
                raise
            log(f"{err} for {url}, retrying")
        time.sleep(2 ** attempt)


def search(predicate, limit=0, offset=0, facets=None, facet_limit=None):
    body = {"predicate": predicate, "limit": limit, "offset": offset}
    if facets:
        body["facets"] = facets
        body["facetLimit"] = facet_limit or 1000
    return request("occurrence/search/predicate", body) or {}


def eq(key, value):
    return {"type": "equals", "key": key, "value": value}


def account_predicate(acc):
    """Records that belong to one account: observed by it, or (role:
    identifier) identified by it on someone else's observation."""
    parts = [eq("DATASET_KEY", acc["dataset"])]
    if acc.get("role") == "identifier":
        parts.append(eq("IDENTIFIED_BY_ID", acc["identified_by_id"]) if acc.get("identified_by_id")
                     else eq("IDENTIFIED_BY", acc["identified_by"]))
        # Leave out the person's own observations; those are counted above.
        # (A "not" on RECORDED_BY_ID drops every record without an ORCID, so
        # match on the observer name instead.)
        parts.append({"type": "not", "predicate": eq("RECORDED_BY", acc["own_name"])})
    else:
        parts.append(eq("RECORDED_BY_ID", acc["recorded_by_id"]) if acc.get("recorded_by_id")
                     else eq("RECORDED_BY", acc["recorded_by"]))
    return {"type": "and", "predicates": parts}


def account_id(acc):
    who = acc.get("recorded_by_id") or acc.get("recorded_by") or acc.get("identified_by_id") or acc.get("identified_by")
    return f"{acc.get('role', 'observer')}:{acc['dataset']}:{who}"


FIELDS = ("kingdom", "phylum", "class", "order", "family", "species", "speciesKey", "vernacularName",
          "country", "countryCode", "stateProvince", "year", "iucnRedListCategory")


def fetch_records(acc):
    pred = account_predicate(acc)
    out, offset = [], 0
    while True:
        page = search(pred, limit=300, offset=offset)
        res = page.get("results", [])
        out += [{k: r[k] for k in FIELDS if r.get(k) is not None} for r in res]
        offset += len(res)
        if page.get("endOfRecords", True) or not res:
            break
    return out


def fetch_papers(dataset):
    papers = {}
    offset = 0
    while True:
        page = request("literature/search", gbifDatasetKey=dataset, limit=500, offset=offset) or {}
        for p in page.get("results", []):
            papers[p["id"]] = gi.new_paper(p)
        offset += len(page.get("results", []))
        if page.get("endOfRecords", True) or not page.get("results"):
            break
    return papers


def replay(download_key, acc):
    """Estimate how many of the account's records were in one download."""
    info = request(f"occurrence/download/{download_key}") or {}
    pred = (info.get("request") or {}).get("predicate")
    if not pred:
        return {"skip": "no filter (SQL or old download)" if info else "not found"}
    created = (info.get("created") or "")[:10]
    parts = [pred, account_predicate(acc)]
    if created:
        parts.append({"type": "lessThanOrEquals", "key": "EVENT_DATE", "value": created})
    res = search({"type": "and", "predicates": parts}, facets=["SPECIES_KEY"], facet_limit=2000)
    if not res:
        return {"skip": "filter not accepted"}
    entry = {"n": res.get("count", 0), "date": created,
             "datasets": info.get("numberDatasets"), "total": info.get("totalRecords")}
    if entry["n"]:
        counts = (res.get("facets") or [{}])[0].get("counts", [])
        entry["species"] = {c["name"]: c["count"] for c in counts}
    return entry


def fetch(cfg, old):
    cache = old.get("download_cache", {})
    max_dl = cfg.get("max_downloads_per_paper", 50)
    accounts, papers = [], {}
    for acc in cfg["accounts"]:
        aid = account_id(acc)
        recs = fetch_records(acc)
        log(f"{aid}: {len(recs)} records")
        lit = fetch_papers(acc["dataset"])
        log(f"  {len(lit)} papers cite the {acc['platform']} dataset")
        acache = cache.setdefault(aid, {})
        keys = sorted({k for p in lit.values() if len(p["download_keys"]) <= max_dl
                       for k in p["download_keys"]} - set(acache))
        log(f"  checking {len(keys)} new downloads ({len(acache)} cached)")
        t0 = time.time()
        with ThreadPoolExecutor(int(os.environ.get("GBIF_THREADS", 4))) as pool:
            for i, (k, entry) in enumerate(zip(keys, pool.map(lambda k: replay(k, acc), keys)), 1):
                acache[k] = entry
                if i % 250 == 0:
                    log(f"  {i}/{len(keys)} downloads, {time.time() - t0:.0f}s")
                    save({**old, "download_cache": cache})
        # Older cache entries may lack the download's size; fill it in for hits.
        def size(k):
            info = request(f"occurrence/download/{k}") or {}
            acache[k]["datasets"], acache[k]["total"] = info.get("numberDatasets"), info.get("totalRecords")
        missing = [k for k, entry in acache.items() if isinstance(entry, dict) and entry.get("n") and "total" not in entry]
        with ThreadPoolExecutor(int(os.environ.get("GBIF_THREADS", 4))) as pool:
            list(pool.map(size, missing))
        used = 0
        for pid, p in lit.items():
            if len(p["download_keys"]) > max_dl:
                continue
            hits = [acache[k] for k in p["download_keys"] if isinstance(acache.get(k), dict) and acache[k].get("n")]
            if not hits:
                continue
            used += 1
            entry = papers.setdefault(pid, {**p, "use": {}})
            entry.pop("datasets", None)
            # A paper can cite several overlapping downloads: take the largest.
            best = max(hits, key=lambda h: h["n"])
            species = Counter()
            for h in hits:
                for s, c in (h.get("species") or {}).items():
                    species[s] = max(species[s], c)
            entry["use"][aid] = {"n": best["n"], "species": dict(species),
                                 # Smallest download (in records) the paper used with my records.
                                 "total": min((h.get("total") or 10**12) for h in hits)}
        log(f"  {used} papers used this account's records")
        accounts.append({**acc, "id": aid, "records": recs,
                         "papers_citing_dataset": len(lit),
                         "papers_no_download": sum(not p["download_keys"] for p in lit.values()),
                         "papers_skipped": sum(len(p["download_keys"]) > max_dl for p in lit.values())})
    names = fetch_common_names(accounts, old.get("common_names", {}))
    return slim({
        "updated": dt.date.today().isoformat(),
        "accounts": accounts,
        "common_names": names,
        "papers": sorted(papers.values(), key=lambda p: (-(p["year"] or 0), p["title"])),
        "download_cache": cache,
    })


def fetch_common_names(accounts, names):
    """English common name per species key, from GBIF's species pages (the
    name GBIF itself shows). iNaturalist records on GBIF carry none. Saved
    between runs; only new species are looked up."""
    keys = {str(r["speciesKey"]) for a in accounts for r in a["records"] if r.get("speciesKey")}

    def lookup(k):
        # GBIF sometimes joins several names with commas; keep the first.
        return k, ((request(f"species/{k}") or {}).get("vernacularName") or "").split(",")[0].strip()
    todo = sorted(keys - set(names))
    with ThreadPoolExecutor(int(os.environ.get("GBIF_THREADS", 4))) as pool:
        names.update(pool.map(lookup, todo))
    log(f"common names: {len(todo)} looked up, {sum(bool(v) for v in names.values())} of {len(names)} have one")
    return names


PAPER_KEYS = ("id", "title", "authors", "year", "source", "type", "topics", "doi", "url", "use")


def slim(data):
    """Keep the saved JSON small: only what the page shows, and a bare 0 for
    downloads that held none of the records."""
    data["papers"] = [{k: p[k] for k in PAPER_KEYS if k in p} for p in data["papers"]]
    for a in data["accounts"]:
        a["records"] = [{k: v for k, v in r.items() if v is not None} for r in a["records"]]
    for acache in data["download_cache"].values():
        for k, entry in acache.items():
            if isinstance(entry, dict) and entry.get("n") == 0:
                acache[k] = 0
    return data


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

# Plain-language names for the classes (and a few phyla) that show up most.
GROUPS = {
    "Aves": "Birds", "Insecta": "Insects", "Magnoliopsida": "Flowering plants (dicots)",
    "Liliopsida": "Flowering plants (monocots)", "Agaricomycetes": "Mushrooms and bracket fungi",
    "Arachnida": "Spiders and kin", "Gastropoda": "Snails and slugs", "Mammalia": "Mammals",
    "Squamata": "Lizards and snakes", "Reptilia": "Reptiles", "Testudines": "Turtles",
    "Amphibia": "Amphibians", "Polypodiopsida": "Ferns", "Pinopsida": "Conifers",
    "Lecanoromycetes": "Lichens", "Bryopsida": "Mosses", "Actinopterygii": "Ray-finned fishes",
    "Bivalvia": "Clams and mussels", "Malacostraca": "Crabs, shrimp and kin", "Anthozoa": "Corals and anemones",
    "Lycopodiopsida": "Clubmosses", "Diplopoda": "Millipedes", "Chilopoda": "Centipedes",
    "Asteroidea": "Sea stars", "Echinoidea": "Sea urchins", "Holothuroidea": "Sea cucumbers",
    "Florideophyceae": "Red algae", "Phaeophyceae": "Brown algae", "Ulvophyceae": "Green algae",
    "Polychaeta": "Bristle worms", "Maxillopoda": "Barnacles and copepods", "Cephalopoda": "Octopuses and squid", "Ascidiacea": "Sea squirts",
    "Hydrozoa": "Hydroids", "Scyphozoa": "Jellyfish", "Myxomycetes": "Slime molds",
    "Sordariomycetes": "Flask fungi", "Pezizomycetes": "Cup fungi", "Elasmobranchii": "Sharks and rays",
    "Gymnolaemata": "Bryozoans", "Demospongiae": "Sponges", "Clitellata": "Earthworms and leeches",
    "Marchantiopsida": "Liverworts", "Jungermanniopsida": "Leafy liverworts", "Sphagnopsida": "Peat mosses",
}
THREATENED = {"CR": "Critically endangered", "EN": "Endangered", "VU": "Vulnerable", "NT": "Near threatened"}


def group_of(r):
    # GBIF's backbone leaves class empty for bony fishes (and, in some
    # versions, reptiles); fall back on the order.
    if not r.get("class") and r.get("phylum") == "Chordata":
        return {"Squamata": "Lizards and snakes", "Testudines": "Turtles",
                "Crocodylia": "Crocodilians"}.get(r.get("order"), "Fishes")
    for k in ("class", "phylum", "kingdom"):
        if r.get(k):
            return GROUPS.get(r[k], r[k])
    return "Unknown"


def species_label(s):
    common = s.get("common")
    return f"{common} (<em>{e(s['name'])}</em>)" if common else f"<em>{e(s['name'])}</em>"


def paired_bar_chart(title, items, names, label):
    """Horizontal bars, two per row (dark, then light). items: (name, a, b)."""
    row, left, right, top_pad, bottom = 30, 150, 34, 4, 26
    w = 440
    h = top_pad + row * len(items) + bottom
    top, ticks = gi.axis_ticks(max([max(a, b) for _, a, b in items] or [0]))
    x = lambda v: left + v * (w - left - right) / top
    legend = ('<div class="impact-legend">' + "".join(
        f'<span><i class="{c}"></i>{e(n)}</span>' for c, n in zip(("bar-direct", "bar-broad"), names)) + "</div>")
    out = [f'<figure class="impact-fig impact-wide"><figcaption>{e(title)}</figcaption>{legend}'
           f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="{e(label)}">']
    for t in ticks:
        out.append(f'<line x1="{x(t):.1f}" x2="{x(t):.1f}" y1="{top_pad}" y2="{h - bottom}" class="grid"/>'
                   f'<text x="{x(t):.1f}" y="{h - bottom + 16}" text-anchor="middle" class="axis">{t}</text>')
    for i, (name, a, b) in enumerate(items):
        yy = top_pad + i * row
        bh = 10
        out.append(f'<text x="{left - 6}" y="{yy + bh + 4:.1f}" text-anchor="end" class="axis">{e(name)}</text>')
        for j, (v, cls, n) in enumerate(((a, "bar-direct", names[0]), (b, "bar-broad", names[1]))):
            by = yy + j * (bh + 2)
            out.append(f'<rect x="{left}" y="{by:.1f}" width="{max(x(v) - left, 1 if v else 0):.1f}" height="{bh}" rx="2" '
                       f'class="{cls}"><title>{e(name)}: {v} {e(n.lower())}</title></rect>'
                       f'<text x="{x(v) + 4:.1f}" y="{by + bh - 1:.1f}" class="val" style="font-size:10px">{v}</text>')
    out.append("</svg></figure>")
    return "".join(out)


def no_zero(svg):
    """Drop the "0" value labels over empty years; they crowd the axis."""
    return re.sub(r'<text [^>]*class="val">0</text>', "", svg)


def paper_short(p):
    link = f"https://doi.org/{p['doi']}" if p.get("doi") else p.get("url")
    title = e(p["title"] or "Untitled")
    title = f'<a href="{e(link)}">{title}</a>' if link else title
    return f"<li>{e(p['authors'])} ({p.get('year') or 'n.d.'}). {title}.</li>"


def paper_li(p, labels):
    link = f"https://doi.org/{p['doi']}" if p.get("doi") else p.get("url")
    title = e(p["title"] or "Untitled")
    title = f'<a href="{e(link)}">{title}</a>' if link else title
    who = " ".join(b for b in (e(p["authors"]), f"({p['year']})" if p.get("year") else "") if b)
    venue = f" <em>{e(p['source'])}</em>." if p["source"] else ""
    if p["type"] == "THESIS":
        venue = " Thesis" + (f", {e(p['source'])}" if p["source"] else "") + "."
    used = "; ".join(f"about {u['n']:,} {labels[a]}"
                     + (f" (in a download of {u['total']:,} records)" if u.get("total", 10**12) < 10**12 else "")
                     for a, u in p["use"].items() if a in labels)
    return f"<li>{who + '. ' if who else ''}{title}.{venue}<div class=\"impact-used\">Used {used}</div></li>"


def render(data, cfg):
    raw = gi.raw
    updated = dt.date.fromisoformat(data["updated"])
    gi.CURRENT_YEAR = updated.year
    accounts = data["accounts"]
    observed = [a for a in accounts if a.get("role", "observer") == "observer"]
    idents = [a for a in accounts if a.get("role") == "identifier"]
    recs = [dict(r, platform=a["platform"]) for a in observed for r in a["records"]]
    labels = {a["id"]: (f"of my {a['platform']} identifications" if a.get("role") == "identifier"
                        else f"of my {a['platform']} records") for a in accounts}
    obs_ids = {a["id"] for a in observed}
    papers = [p for p in data["papers"] if obs_ids & set(p["use"])]
    id_papers = [p for p in data["papers"] if set(p["use"]) - obs_ids]
    limit = cfg.get("focused_max_records", 100000)

    def focused(p, ids):
        return any(u.get("total", 10**12) <= limit for a, u in p["use"].items() if a in ids)
    direct = [p for p in papers if focused(p, obs_ids)]
    broad = [p for p in papers if not focused(p, obs_ids)]

    names = {k: v.split(",")[0].strip() for k, v in data.get("common_names", {}).items()}
    species = {}
    for r in recs:
        if r.get("speciesKey"):
            s = species.setdefault(str(r["speciesKey"]), {"name": r["species"], "common": None,
                                                         "group": group_of(r), "records": 0})
            s["records"] += 1
            s["common"] = s["common"] or r.get("vernacularName") or names.get(str(r["speciesKey"])) or None
    countries = Counter(r.get("country") or "Unknown" for r in recs)
    threatened = {k for k, s in species.items()
                  if any(r.get("iucnRedListCategory") in THREATENED and str(r.get("speciesKey")) == k for r in recs)}

    out = [f"*Updated {updated.strftime('%B %-d, %Y')}. Records from "
           + " and ".join(f"{a['platform']}" for a in observed) + " as published on GBIF.*\n"]
    tiles = [(len(recs), "records"), (len(species), "species"), (len(countries), "countries"),
             (len(papers), f"publications used my records ({len(direct)} focused studies)")]
    out.append(raw('<div class="impact-tiles">' + "".join(
        f'<div class="impact-tile"><div class="num">{v:,}</div><div class="lbl">{e(l)}</div></div>'
        for v, l in tiles) + "</div>"))

    # Observed vs identified, side by side.
    def stats(rs):
        return [f"{len(rs):,}", f"{len({r['speciesKey'] for r in rs if r.get('speciesKey')}):,}",
                f"{len({r.get('countryCode') for r in rs if r.get('countryCode')}):,}"]
    id_recs = [r for a in idents for r in a["records"]]
    rows = [[f"Observed on {e(a['platform'])}"] + stats(a["records"]) for a in observed]
    rows.append(["<strong>All my observations</strong>"] + [f"<strong>{v}</strong>" for v in stats(recs)])
    rows += [[f"Identified for others on {e(a['platform'])}"] + stats(a["records"]) for a in idents]
    if idents:
        both = recs + id_recs
        rows.append(["<strong>Observed or identified</strong>"] + [f"<strong>{v}</strong>" for v in stats(both)])
    out.append(raw(gi.table(["", "Observations", "Species", "Countries"], rows, "impact-num impact-breakdown")))

    # ---- What I've recorded
    out.append("## What I've recorded {#records}\n")
    by_group = defaultdict(lambda: {"records": 0, "species": set()})
    for r in recs:
        g = by_group[group_of(r)]
        g["records"] += 1
        if r.get("speciesKey"):
            g["species"].add(r["speciesKey"])
    id_group = defaultdict(set)
    for r in id_recs:
        if r.get("speciesKey"):
            id_group[group_of(r)].add(r["speciesKey"])
    for g in id_group:
        by_group[g]  # groups I only identified still get a row
    groups = sorted(by_group.items(), key=lambda kv: -len(kv[1]["species"] | id_group.get(kv[0], set())))
    plats = [a["platform"] for a in observed]
    years = sorted({r["year"] for r in recs if r.get("year")})
    span = list(range(years[0], max(years[-1], updated.year) + 1)) if years else []
    classes = ["bar-direct", "bar-broad", "bar-thesis"]
    per_year = [(classes[i % 3], f"{pl} records", [sum(r.get("year") == y and r["platform"] == pl for r in recs)
                                                  for y in span]) for i, pl in enumerate(plats)]
    legend = ('<div class="impact-legend">' + "".join(
        f'<span><i class="{c}"></i>{e(pl)}</span>' for (c, _, _), pl in zip(per_year, plats)) + "</div>")
    top_groups = [(g, len(v["species"])) for g, v in groups[:12]]
    top_countries = countries.most_common(10)
    charts = [
        (paired_bar_chart("Species by group", [(g, len(v["species"]), len(id_group.get(g, ()))) for g, v in groups[:12]],
                          ("Observed", "Identified for others"), "Number of species I observed and identified in each group")
         if idents else gi.bar_chart("Species recorded, by group", top_groups, "Number of species recorded in each group")),
        gi.column_chart("Records per year", span, per_year, "Records per year by platform")
          .replace("</figcaption>", "</figcaption>" + legend, 1),
        gi.bar_chart("Records by country", top_countries, "Number of records in each country"),
    ]
    out.append(raw('<div class="impact-charts">' + "".join(no_zero(c) for c in charts) + "</div>"))
    states = Counter(f"{r['stateProvince']}, {r.get('country') or ''}".rstrip(", ")
                     for r in recs if r.get("stateProvince")).most_common(15)
    out.append(raw('<details class="impact-table"><summary>Show the numbers as tables</summary>'
                   + gi.table(["Group", "Species observed", "Observations", "Species identified for others"],
                              [[e(g), len(v["species"]), f"{v['records']:,}", len(id_group.get(g, ()))]
                               for g, v in groups], "impact-num")
                   + gi.table(["Country", "Records"], [[e(c), f"{n:,}"] for c, n in countries.most_common()], "impact-num")
                   + gi.table(["State or province", "Records"], [[e(s), f"{n:,}"] for s, n in states], "impact-num")
                   + "</details>"))
    if threatened:
        cats = {str(r["speciesKey"]): r["iucnRedListCategory"] for r in recs
                if r.get("iucnRedListCategory") in THREATENED and r.get("speciesKey")}
        order = list(THREATENED)
        rows = sorted(threatened, key=lambda k: (order.index(cats[k]), species[k]["name"]))
        n_thr = sum(cats[k] != "NT" for k in rows)
        out.append(f"{len(rows)} of the species I have recorded are on the International Union for Conservation of Nature (IUCN) Red List as near threatened "
                   f"or worse, {n_thr} of them as threatened (vulnerable, endangered or critically endangered).\n")
        out.append(raw(f'<details class="impact-table"><summary>Show the {len(rows)} species</summary>'
                       + gi.table(["Species", "Group", "Red List status", "My records"],
                                  [[species_label(species[k]), e(species[k]["group"]), THREATENED[cats[k]],
                                    species[k]["records"]] for k in rows])
                       + "</details>"))

    # ---- How the records are used
    out.append("## How my records are used {#use}\n")
    pspan = sorted({p["year"] for p in papers if p.get("year")})
    pspan = list(range(pspan[0], max(pspan[-1], updated.year) + 1)) if pspan else []
    topics = Counter(t for p in papers for t in p["topics"]).most_common(8)
    topics = [(gi.TOPIC_NAMES.get(k, k.replace("_", " ").capitalize()), v) for k, v in topics]
    used_species = Counter()
    for p in direct:
        for a, u in p["use"].items():
            if a in obs_ids:
                for s in u["species"]:
                    used_species[s] += 1
    top_used = [(species[s]["common"] or species[s]["name"], n) for s, n in used_species.most_common(10) if s in species]
    charts = [
        gi.column_chart("Publications per year", pspan,
                        [("bar-direct", "focused studies", [sum(p.get("year") == y for p in direct) for y in pspan]),
                         ("bar-broad", "part of a large analysis", [sum(p.get("year") == y for p in broad) for y in pspan])],
                        "Publications per year that used my records")
          .replace("</figcaption>", "</figcaption>" + '<div class="impact-legend"><span><i class="bar-direct">'
                   '</i>Focused study</span><span><i class="bar-broad"></i>Part of a large analysis</span></div>', 1),
        gi.bar_chart("Research topics (GBIF-tagged)", topics, "Research topics of those publications, tagged by GBIF"),
        gi.bar_chart("My species in the most focused studies", top_used,
                     "Number of focused studies that used my records of each species"),
    ]
    out.append(raw('<div class="impact-charts">' + "".join(no_zero(c) for c in charts) + "</div>"))
    out.append(f"{len(used_species):,} of the {len(species):,} species I have recorded appear in at least one focused study.\n")
    notes = "; ".join(f"{a['papers_no_download']:,} of the {a['papers_citing_dataset']:,} that cite {a['platform']}"
                      for a in observed)
    out.append('<p class="impact-source">Source: GBIF. For every publication that cites the '
               + " or ".join(plats) + " dataset on GBIF, the search behind each GBIF download it cites "
               "is re-run, limited to my records observed on or before the download date. The count is "
               "an estimate and runs a little high (about 15% in one check), because records uploaded "
               "after a download can match its search. Publications that cite a dataset without a GBIF "
               f"download can't be checked and are left out ({e(notes)}). eBird data is also shared "
               "directly by the Cornell Lab, and research that uses that copy isn't tracked here.</p>\n")
    out.append(f"### Focused studies ({len(direct)}) {{#direct}}\n")
    out.append(f"These drew on a GBIF download of {limit:,} records or fewer that included my records, "
               "so each record carried more weight.\n")
    # Smallest downloads first: there my records were a larger share of the data.
    weight = lambda p: min(u.get("total", 10**12) for a, u in p["use"].items() if a in obs_ids)
    top = sorted(direct, key=weight)[:10]
    out.append("The ten with the smallest downloads:\n")
    out.append(raw('<ul class="impact-papers">' + "".join(paper_li(p, labels) for p in top) + "</ul>"))
    out.append(raw(f'<details><summary>Show all {len(direct)}, newest first</summary><ul class="impact-papers">'
                   + "".join(paper_li(p, labels) for p in direct) + "</ul></details>"))
    out.append(f"### Part of a large analysis ({len(broad)}) {{#broad}}\n")
    out.append("These used very large downloads, often every bird record or all of GBIF, "
               "so my records are a tiny share of the data.\n")
    out.append(raw(f'<details><summary>Show all {len(broad)}</summary><ul class="impact-papers impact-short">'
                   + "".join(paper_short(p) for p in broad) + "</ul></details>"))

    # ---- Identifications
    for a in idents:
        n = len(a["records"])
        ip = [p for p in id_papers if a["id"] in p["use"]]
        idg = Counter(group_of(r) for r in a["records"]).most_common(10)
        out.append(f"## Identifications on {e(a['platform'])} {{#identifications}}\n")
        ifocus = [p for p in ip if focused(p, {a["id"]})]
        out.append(f"GBIF credits me as the identifier on {n:,} research-grade {e(a['platform'])} observations "
                   f"made by other people. About {len(ip):,} publications used some of them, "
                   f"{len(ifocus)} of them focused studies.\n")
        out.append(raw('<div class="impact-charts">'
                       + gi.bar_chart("Identifications by group", idg, "Number of identifications in each group")
                       + "</div>"))
        out.append('<p class="impact-source">GBIF lists one identifier per observation: the person whose '
                   "identification matches the community's final answer. When others agreed with my "
                   "identification, or I agreed with someone else's, only one of us is credited, so this "
                   "counts far fewer identifications than I have made on iNaturalist.</p>\n")
        if ifocus:
            out.append(raw(f'<details><summary>Show the {len(ifocus)} focused studies</summary><ul class="impact-papers">'
                           + "".join(paper_li(p, {a["id"]: labels[a["id"]]}) for p in ifocus) + "</ul></details>"))

    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text("\n".join(out))


def save(data):
    """One top-level key per line: compact, but a monthly diff still shows
    which parts changed (the workflow counts changed lines)."""
    DATA.write_text("{\n" + ",\n".join(f"{json.dumps(k)}: {json.dumps(v, ensure_ascii=False, separators=(',', ':'))}"
                                       for k, v in data.items()) + "\n}\n")


def main():
    cfg = yaml.safe_load(CONFIG.read_text())
    old = json.loads(DATA.read_text()) if DATA.exists() else {}
    if "--render" in sys.argv:
        if not old.get("accounts"):
            sys.exit("No saved data yet; run without --render first.")
        data = old
    else:
        data = fetch(cfg, old)
        save(data)
    render(data, cfg)


if __name__ == "__main__":
    main()
