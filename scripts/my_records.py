#!/usr/bin/env python3
"""Build the Citizen Science Observations page so that it matches Alexis's
page on Columba (https://columba-science.org).

    python3 scripts/my_records.py            # fetch what changed, then render
    python3 scripts/my_records.py --render   # only rebuild the page from saved data

Settings: data/my_records.yml. Saved data: data/my_records.json.
Page content: _generated/my-records.md (included by my-records.qmd).

Where the numbers come from
---------------------------
Columba does the matching of records to publications, for observations and for
identifications, and publishes the result as a JSON file. This script reads
that file, so the two pages always count the same way. The details Columba
doesn't publish (platform by year, states, Red List status, common names) come
from the observations themselves, read from the GBIF API.

It runs every day (.github/workflows/observations.yml), and writes nothing
unless the Columba page has changed.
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


def search(predicate, limit=0, offset=0):
    return request("occurrence/search/predicate", {"predicate": predicate, "limit": limit, "offset": offset}) or {}


def eq(key, value):
    return {"type": "equals", "key": key, "value": value}


def account_predicate(acc):
    """The records that one account observed."""
    who = (eq("RECORDED_BY_ID", acc["recorded_by_id"]) if acc.get("recorded_by_id")
           else eq("RECORDED_BY", acc["recorded_by"]))
    return {"type": "and", "predicates": [eq("DATASET_KEY", acc["dataset"]), who]}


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


PAPER_KEYS = ("id", "title", "authors", "year", "source", "type", "topics", "doi", "url")


def fetch_columba(cfg):
    """The parts of the Columba page that this page shows. A paper that used
    both observations and identifications is listed once."""
    req = urllib.request.Request(cfg["columba"]["data"], headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=120) as r:
        d = json.load(r)
    papers = {}
    for field, found in (("observed", d["papers"]), ("identified", d["identifiedPapers"])):
        for p in found:
            entry = papers.setdefault(p["id"], {**{k: p.get(k) for k in PAPER_KEYS}, "use": {}})
            entry["use"][field] = {k: p.get(k) for k in ("n", "total", "focused")}
    if not papers or not d["observed"]["records"]:
        sys.exit("The Columba file has no records or papers in it, so the page was left as it is.")
    return {
        "checked": d["updated"],
        "observed": {k: d["observed"][k] for k in ("records", "species", "countries", "groups")},
        "identified": {k: d["identified"][k] for k in ("records", "species", "countries", "groups")},
        "used_species": d["usedSpecies"],
        "used_species_total": d["usedSpeciesTotal"],
        "either": {k: d["either"][k] for k in ("records", "species", "countries")},
        "papers": sorted(papers.values(), key=lambda p: (-(p["year"] or 0), p["title"] or "", p["id"])),
    }


def same(a, b):
    """Whether two Columba reads differ in anything but their date."""
    strip = lambda c: {k: v for k, v in (c or {}).items() if k != "checked"}
    return strip(a) == strip(b)


def fetch(cfg, old):
    """New data, or None when the Columba page hasn't changed."""
    columba = fetch_columba(cfg)
    if same(columba, old.get("columba")):
        return None
    accounts = []
    for acc in cfg["accounts"]:
        recs = fetch_records(acc)
        log(f"{acc['platform']}: {len(recs)} records")
        if not recs:
            sys.exit(f"GBIF returned no {acc['platform']} records, so the page was left as it is.")
        accounts.append({**acc, "records": recs})
    return {
        "updated": columba["checked"],
        "accounts": accounts,
        "common_names": fetch_common_names(accounts, old.get("common_names", {})),
        "columba": columba,
    }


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


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

# Plain-language names for the classes (and a few phyla) that show up most.
GROUPS = {
    "Aves": "Birds", "Insecta": "Insects", "Magnoliopsida": "Flowering plants",
    "Liliopsida": "Orchids, grasses and lilies", "Agaricomycetes": "Mushrooms and kin",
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


def columba_groups(part):
    """{group: {records, species}}; plain names for the few Columba leaves in Latin."""
    out = defaultdict(lambda: {"records": 0, "species": 0})
    for g in part["groups"]:
        row = out[GROUPS.get(g["name"], g["name"])]
        row["records"] += g["n"]
        row["species"] += g["species"]
    return out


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


NO_SIZE = 10**12


def smallest(p):
    """Size of the smallest download the paper used with these records in it."""
    return min(u["total"] or NO_SIZE for u in p["use"].values())


def paper_li(p, labels):
    link = f"https://doi.org/{p['doi']}" if p.get("doi") else p.get("url")
    title = e(p["title"] or "Untitled")
    title = f'<a href="{e(link)}">{title}</a>' if link else title
    who = " ".join(b for b in (e(p["authors"]), f"({p['year']})" if p.get("year") else "") if b)
    venue = f" <em>{e(p['source'])}</em>." if p["source"] else ""
    if p["type"] == "THESIS":
        venue = " Thesis" + (f", {e(p['source'])}" if p["source"] else "") + "."
    used = " and ".join(f"about {p['use'][k]['n']:,} {label}" for k, label in labels.items() if k in p["use"])
    size = smallest(p)
    if size < NO_SIZE:
        used += f" (in a download of {size:,} records)"
    return f"<li>{who + '. ' if who else ''}{title}.{venue}<div class=\"impact-used\">Used {used}</div></li>"


def render(data, cfg):
    raw = gi.raw
    updated = dt.date.fromisoformat(data["updated"])
    gi.CURRENT_YEAR = updated.year
    observed = data["accounts"]
    columba = data["columba"]
    seen, named = columba["observed"], columba["identified"]
    recs = [dict(r, platform=a["platform"]) for a in observed for r in a["records"]]
    labels = {"observed": "of my observations", "identified": "of my identifications"}
    papers = columba["papers"]
    with_obs = [p for p in papers if "observed" in p["use"]]
    with_ids = [p for p in papers if "identified" in p["use"]]
    focused = lambda p: any(u["focused"] for u in p["use"].values())
    direct = [p for p in papers if focused(p)]
    broad = [p for p in papers if not focused(p)]
    limit = cfg.get("focused_max_records", 100000)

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
    tiles = [(seen["records"], "observations"), (seen["species"], "species observed"),
             (named["records"], "observations identified for others"),
             (len(papers), f"publications used these records ({len(direct)} focused studies)")]
    out.append(raw('<div class="impact-tiles">' + "".join(
        f'<div class="impact-tile"><div class="num">{v:,}</div><div class="lbl">{e(l)}</div></div>'
        for v, l in tiles) + "</div>"))

    # Observed vs identified, side by side.
    def stats(rs):
        return [f"{len(rs):,}", f"{len({r['speciesKey'] for r in rs if r.get('speciesKey')}):,}",
                f"{len({r.get('countryCode') for r in rs if r.get('countryCode')}):,}"]
    totals = lambda part: [f"{part['records']:,}", f"{part['species']:,}", f"{len(part['countries']):,}"]
    rows = [[f"Observed on {e(a['platform'])}"] + stats(a["records"]) for a in observed]
    rows.append(["<strong>All my observations</strong>"] + [f"<strong>{v}</strong>" for v in totals(seen)])
    rows.append(["Identified for others"] + totals(named))
    rows.append(["<strong>Observed or identified</strong>"]
                + [f"<strong>{columba['either'][k]:,}</strong>" for k in ("records", "species", "countries")])
    out.append(raw(gi.table(["", "Observations", "Species", "Countries"], rows, "impact-num impact-breakdown")))

    # ---- What I've recorded
    out.append("## What I've recorded {#records}\n")
    obs_group, id_group = columba_groups(seen), columba_groups(named)
    # Groups I only identified still get a row.
    groups = sorted(set(obs_group) | set(id_group), key=lambda g: (-obs_group[g]["species"] - id_group[g]["species"], g))
    plats = [a["platform"] for a in observed]
    years = sorted({r["year"] for r in recs if r.get("year")})
    span = list(range(years[0], max(years[-1], updated.year) + 1)) if years else []
    classes = ["bar-direct", "bar-broad", "bar-thesis"]
    per_year = [(classes[i % 3], f"{pl} records", [sum(r.get("year") == y and r["platform"] == pl for r in recs)
                                                  for y in span]) for i, pl in enumerate(plats)]
    legend = ('<div class="impact-legend">' + "".join(
        f'<span><i class="{c}"></i>{e(pl)}</span>' for (c, _, _), pl in zip(per_year, plats)) + "</div>")
    top_countries = countries.most_common(10)
    charts = [
        paired_bar_chart("Species by group", [(g, obs_group[g]["species"], id_group[g]["species"]) for g in groups[:12]],
                         ("Observed", "Identified for others"), "Number of species I observed and identified in each group"),
        gi.column_chart("Records per year", span, per_year, "Records per year by platform")
          .replace("</figcaption>", "</figcaption>" + legend, 1),
        gi.bar_chart("Records by country", top_countries, "Number of records in each country"),
    ]
    out.append(raw('<div class="impact-charts">' + "".join(no_zero(c) for c in charts) + "</div>"))
    states = Counter(f"{r['stateProvince']}, {r.get('country') or ''}".rstrip(", ")
                     for r in recs if r.get("stateProvince")).most_common(15)
    out.append(raw('<details class="impact-table"><summary>Show the numbers as tables</summary>'
                   + gi.table(["Group", "Species observed", "Observations", "Species identified for others"],
                              [[e(g), obs_group[g]["species"], f"{obs_group[g]['records']:,}", id_group[g]["species"]]
                               for g in groups], "impact-num")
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
    top_used = [(names.get(str(key)) or name, n) for name, n, key in columba["used_species"][:10]]
    out.append(f"Of these {len(papers):,} publications, {len(with_obs):,} had my own observations in their data and "
               f"{len(with_ids):,} had observations I identified for other people. "
               f"{len(with_obs) + len(with_ids) - len(papers):,} had both, and count once.\n")
    charts = [
        gi.column_chart("Publications per year", pspan,
                        [("bar-direct", "focused studies", [sum(p.get("year") == y for p in direct) for y in pspan]),
                         ("bar-broad", "part of a large analysis", [sum(p.get("year") == y for p in broad) for y in pspan])],
                        "Publications per year that used records I observed or identified")
          .replace("</figcaption>", "</figcaption>" + '<div class="impact-legend"><span><i class="bar-direct">'
                   '</i>Focused study</span><span><i class="bar-broad"></i>Part of a large analysis</span></div>', 1),
        gi.bar_chart("Research topics (GBIF-tagged)", topics, "Research topics of those publications, tagged by GBIF"),
        gi.bar_chart("Species I observed in the most focused studies", top_used,
                     "Number of focused studies that used my observations of each species"),
    ]
    out.append(raw('<div class="impact-charts">' + "".join(no_zero(c) for c in charts) + "</div>"))
    out.append(f"{columba['used_species_total']:,} of the {seen['species']:,} species I have recorded appear in at least "
               "one focused study.\n")
    out.append(f'<p class="impact-source">Source: <a href="{e(cfg["columba"]["page"])}">my page on Columba</a>, which '
               "compares my records with the search behind each GBIF download that a publication cites "
               f'(<a href="{e(cfg["columba"]["how"])}">how it works</a>). The counts are estimates. '
               "eBird data is also shared directly by the Cornell Lab, and research that uses that copy "
               "isn't tracked here.</p>\n")
    out.append(f"### Focused studies ({len(direct)}) {{#direct}}\n")
    out.append(f"These drew on a GBIF download of {limit:,} records or fewer that included records "
               "I observed or identified, so each record carried more weight.\n")
    # Smallest downloads first: there my records were a larger share of the data.
    top = sorted(direct, key=smallest)[:10]
    out.append("The ten with the smallest downloads:\n")
    out.append(raw('<ul class="impact-papers">' + "".join(paper_li(p, labels) for p in top) + "</ul>"))
    out.append(raw(f'<details><summary>Show all {len(direct)}, newest first</summary><ul class="impact-papers">'
                   + "".join(paper_li(p, labels) for p in direct) + "</ul></details>"))
    out.append(f"### Part of a large analysis ({len(broad)}) {{#broad}}\n")
    out.append("Most of these used very large downloads, often every bird record or all of GBIF, "
               "so my records are a tiny share of the data.\n")
    out.append(raw(f'<details><summary>Show all {len(broad)}</summary><ul class="impact-papers impact-short">'
                   + "".join(paper_short(p) for p in broad) + "</ul></details>"))

    # ---- Identifications
    out.append("## Identifications {#identifications}\n")
    out.append(f"I have identified {named['records']:,} observations made by other people. "
               f"{len(with_ids):,} publications used some of them, "
               f"{sum(p['use']['identified']['focused'] for p in with_ids)} of them focused studies.\n")
    idg = sorted(((g, v["records"]) for g, v in id_group.items()), key=lambda gv: -gv[1])[:10]
    out.append(raw('<div class="impact-charts">'
                   + gi.bar_chart("Identifications by group", idg, "Number of identifications in each group")
                   + "</div>"))
    out.append('<p class="impact-source">This counts every research-grade iNaturalist observation I added an identification to '
               "that is on GBIF, including those where GBIF lists someone else as the identifier.</p>\n")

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
        if not old.get("columba"):
            sys.exit("No saved data yet; run without --render first.")
        data = old
    else:
        data = fetch(cfg, old)
        if data is None:
            print("The Columba page hasn't changed.")
            return
        save(data)
    render(data, cfg)


if __name__ == "__main__":
    main()
