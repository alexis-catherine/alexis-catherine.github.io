#!/usr/bin/env python3
"""Track how the GBIF datasets Alexis published through CEHL and Mohonk are reused.

    python3 scripts/gbif_impact.py            # fetch from the GBIF API, then render
    python3 scripts/gbif_impact.py --render   # only rebuild the page from saved data

Settings: data/gbif_impact.yml. Saved data: data/gbif_impact.json.
Page content: _generated/data-impact.md (included by data-impact.qmd).

GBIF's literature tracker links a paper to a dataset when the paper cites the
dataset's DOI or cites a GBIF download that contains the dataset's records.
Many of those downloads cover thousands of datasets, so each paper is sorted
into "direct use" (cites the dataset itself, or a download of at most
`direct_use_max_datasets` datasets that includes it) or "part of a large
analysis" (everything else).

The run is a monthly GitHub Action (.github/workflows/data-impact.yml).
Download sizes never change, so they are cached in the JSON between runs.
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
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "data" / "gbif_impact.yml"
DATA = ROOT / "data" / "gbif_impact.json"
OUT = ROOT / "_generated" / "data-impact.md"
API = "https://api.gbif.org/v1"
VERBOSE = bool(os.environ.get("GBIF_VERBOSE"))


# --------------------------------------------------------------------------
# Fetching
# --------------------------------------------------------------------------

def get(path, **params):
    url = f"{API}/{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
    req = urllib.request.Request(url, headers={"User-Agent": "personal-site-data-reuse-tracker/1.0"})
    if VERBOSE:
        log(f"GET {url}")
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if attempt == 4:
                raise
            log(f"HTTP {e.code} for {url}, retrying")
        except (urllib.error.URLError, TimeoutError) as err:
            if attempt == 4:
                raise
            log(f"{err} for {url}, retrying")
        time.sleep(2 ** attempt)


def paged(path, limit=200, **params):
    offset = 0
    while True:
        page = get(path, limit=limit, offset=offset, **params) or {}
        results = page.get("results", [])
        yield from results
        offset += len(results)
        if page.get("endOfRecords", True) or not results:
            break


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def new_paper(p):
    return {
        "id": p["id"],
        "title": (p.get("title") or "").strip(),
        "authors": short_authors(p.get("authors")),
        "year": p.get("year"),
        "source": p.get("source") or "",
        "type": p.get("literatureType") or "UNKNOWN",
        "peer_review": bool(p.get("peerReview")),
        "topics": p.get("topics") or [],
        "keywords": p.get("keywords") or [],
        "abstract": (p.get("abstract") or "").strip(),
        "countries": p.get("countriesOfResearcher") or [],
        "doi": (p.get("identifiers") or {}).get("doi"),
        "url": (p.get("websites") or [None])[0],
        "download_keys": p.get("gbifDownloadKey") or [],
        "datasets": [],
    }


def short_authors(authors):
    names = [a.get("lastName") or a.get("firstName") or "" for a in authors or []]
    names = [n for n in names if n]
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} & {names[1]}"
    return f"{names[0]} et al."


def fetch(cfg, old):
    exclude = set(cfg.get("exclude_datasets") or [])
    datasets = {}
    for pub in cfg["publishers"]:
        for d in paged(f"organization/{pub['key']}/publishedDataset"):
            if d["key"] in exclude:
                continue
            datasets[d["key"]] = {"key": d["key"], "title": d.get("title", ""),
                                  "doi": d.get("doi"), "publisher": pub["short"]}
    for key in cfg.get("extra_datasets") or []:
        d = get(f"dataset/{key}")
        if d:
            datasets[key] = {"key": key, "title": d.get("title", ""),
                             "doi": d.get("doi"), "publisher": "Other"}
    log(f"{len(datasets)} datasets")

    def dataset_info(d):
        key = d["key"]
        occ = get("occurrence/search", datasetKey=key, limit=0) or {}
        dl = get(f"occurrence/download/dataset/{key}", limit=1) or {}
        lit = list(paged("literature/search", limit=500, gbifDatasetKey=key))
        return d, occ.get("count", 0), dl.get("count", 0), lit

    papers = {}
    with ThreadPoolExecutor(8) as pool:
        for i, (d, records, downloads, lit) in enumerate(pool.map(dataset_info, datasets.values()), 1):
            d["records"], d["downloads"] = records, downloads
            for p in lit:
                entry = papers.setdefault(p["id"], new_paper(p))
                entry["datasets"].append(d["key"])
            if i % 25 == 0 or i == len(datasets):
                log(f"  {i}/{len(datasets)} datasets, {len(papers)} papers so far")
    log(f"{len(papers)} papers")

    # Sort papers into direct use vs part of a large analysis.
    cache = old.get("download_cache", {})
    ours = set(datasets)
    limit = cfg.get("direct_use_max_datasets", 100)
    max_keys = cfg.get("max_downloads_checked_per_paper", 25)

    def download_info(k):
        info = get(f"occurrence/download/{k}") or {}
        n = info.get("numberDatasets")
        entry = {"n": n}
        if n is not None and n <= limit:
            # Only our datasets are kept. A download is a fixed snapshot, so
            # datasets published later can never be in it.
            entry["ours"] = sorted(ours.intersection(
                r["datasetKey"] for r in paged(f"occurrence/download/{k}/datasets", limit=limit + 1)))
        return k, entry

    todo = sorted({k for p in papers.values() if len(p["download_keys"]) <= max_keys
                   for k in p["download_keys"]} - set(cache))
    log(f"checking {len(todo)} new downloads ({len(cache)} cached)")
    with ThreadPoolExecutor(8) as pool:
        for i, (k, entry) in enumerate(pool.map(download_info, todo), 1):
            cache[k] = entry
            if i % 200 == 0:
                log(f"  {i}/{len(todo)} downloads")

    for p in papers.values():
        keys = p["download_keys"]
        if not keys:
            p["use"] = "direct"          # cites the dataset DOI itself
            continue
        p["use"] = "broad"
        if len(keys) > max_keys:
            continue
        via = [k for k in keys if cache.get(k, {}).get("ours")]
        if via:
            p["use"] = "direct"
            p["direct_via"] = via

    for d in datasets.values():
        linked = [p for p in papers.values() if d["key"] in p["datasets"]]
        d["papers"] = len(linked)
        d["direct"] = sum(p["use"] == "direct" for p in linked)

    return {
        "updated": dt.date.today().isoformat(),
        "settings": {"direct_use_max_datasets": limit},
        "datasets": sorted(datasets.values(), key=lambda d: (-d["papers"], d["title"])),
        "papers": sorted(papers.values(), key=lambda p: (-(p["year"] or 0), p["title"])),
        "download_cache": cache,
    }


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

TOPIC_NAMES = {
    "AGRICULTURE": "Agriculture", "BIODIVERSITY_SCIENCE": "Biodiversity science",
    "BIOGEOGRAPHY": "Biogeography", "CITIZEN_SCIENCE": "Community science",
    "CLIMATE_CHANGE": "Climate change", "CONSERVATION": "Conservation",
    "DATA_MANAGEMENT": "Data management", "DATA_PAPER": "Data papers",
    "ECOLOGY": "Ecology", "ECOSYSTEM_SERVICES": "Ecosystem services",
    "EVOLUTION": "Evolution", "FRESHWATER": "Freshwater", "HUMAN_HEALTH": "Human health",
    "INVASIVES": "Invasive species", "MARINE": "Marine", "PHYLOGENETICS": "Phylogenetics",
    "SPECIES_DISTRIBUTIONS": "Species distributions", "TAXONOMY": "Taxonomy",
}

e = html.escape


def themes_for(paper, themes):
    text = " ".join([paper.get("title", ""), paper.get("abstract", ""), " ".join(paper.get("keywords", []))])
    return [t["name"] for t in themes
            if any(re.search(r"\b" + pat, text, re.I) for pat in t["patterns"])]


def axis_ticks(v):
    """Gridline values from 0 to a round number at or above v, at most 5 steps."""
    v = max(v, 1)
    mag = 1
    while True:
        for m in (1, 2, 5):
            step = m * mag
            if -(-v // step) <= 5:
                top = step * -(-v // step)
                return top, list(range(0, top + 1, step))
        mag *= 10


def column_chart(title, labels, series, label):
    """Vertical bars, one per label. series: list of (css class, name, values), stacked bottom up."""
    w, h, left, right, top_pad, bottom = 360, 250, 34, 8, 22, 40
    totals = [sum(s[2][i] for s in series) for i in range(len(labels))]
    top, ticks = axis_ticks(max(totals or [0]))
    plot_h = h - top_pad - bottom
    slot = (w - left - right) / max(len(labels), 1)
    bw = min(40, slot * 0.62)
    y = lambda v: h - bottom - v * plot_h / top
    out = [f'<figure class="impact-fig"><figcaption>{e(title)}</figcaption>'
           f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="{e(label)}">']
    for t in ticks:
        out.append(f'<line x1="{left}" x2="{w - right}" y1="{y(t):.1f}" y2="{y(t):.1f}" class="grid"/>'
                   f'<text x="{left - 6}" y="{y(t) + 4:.1f}" text-anchor="end" class="axis">{t}</text>')
    every = 1 if len(labels) <= 8 else 2
    for i, lab in enumerate(labels):
        x = left + i * slot + (slot - bw) / 2
        base = 0
        for cls, name, vals in series:
            v = vals[i]
            if not v:
                continue
            gap = 2 if base else 0
            y_top, y_bot = y(base + v), y(base) - gap
            out.append(f'<rect x="{x:.1f}" y="{y_top:.1f}" width="{bw:.1f}" height="{max(y_bot - y_top, 1):.1f}" '
                       f'rx="2" class="{cls}"><title>{lab}: {v} {e(name)}</title></rect>')
            base += v
        out.append(f'<text x="{x + bw / 2:.1f}" y="{y(totals[i]) - 5:.1f}" text-anchor="middle" class="val">{totals[i]}</text>')
        if i % every == 0 or i == len(labels) - 1:
            text = e(str(lab))
            out.append(f'<text x="{x + bw / 2:.1f}" y="{h - bottom + 16}" text-anchor="middle" class="axis">{text}</text>')
            if lab == CURRENT_YEAR:
                out.append(f'<text x="{x + bw / 2:.1f}" y="{h - bottom + 30}" text-anchor="middle" class="axis">(to date)</text>')
    out.append("</svg></figure>")
    return "".join(out)


def bar_chart(title, items, label):
    """Horizontal bars, items: list of (name, value), largest first."""
    row, left, right, top_pad, bottom = 24, 140, 34, 4, 26
    w = 440
    h = top_pad + row * len(items) + bottom
    top, ticks = axis_ticks(max([v for _, v in items] or [0]))
    x = lambda v: left + v * (w - left - right) / top
    out = [f'<figure class="impact-fig impact-wide"><figcaption>{e(title)}</figcaption>'
           f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="{e(label)}">']
    for t in ticks:
        out.append(f'<line x1="{x(t):.1f}" x2="{x(t):.1f}" y1="{top_pad}" y2="{h - bottom}" class="grid"/>'
                   f'<text x="{x(t):.1f}" y="{h - bottom + 16}" text-anchor="middle" class="axis">{t}</text>')
    for i, (name, v) in enumerate(items):
        yy = top_pad + i * row
        bh = row * 0.62
        out.append(f'<text x="{left - 6}" y="{yy + bh / 2 + 4:.1f}" text-anchor="end" class="axis">{e(name)}</text>'
                   f'<rect x="{left}" y="{yy:.1f}" width="{max(x(v) - left, 1):.1f}" height="{bh:.1f}" rx="2" '
                   f'class="bar-main"><title>{e(name)}: {v}</title></rect>'
                   f'<text x="{x(v) + 4:.1f}" y="{yy + bh / 2 + 4:.1f}" class="val">{v}</text>')
    out.append("</svg></figure>")
    return "".join(out)


def table(headers, rows, cls=""):
    head = "".join(f"<th>{e(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return (f'<div class="table-responsive"><table class="table table-sm {cls}">'
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>")


def paper_li(p, titles):
    link = f"https://doi.org/{p['doi']}" if p.get("doi") else p.get("url")
    title = e(p["title"] or "Untitled")
    title = f'<a href="{e(link)}">{title}</a>' if link else title
    who = " ".join(b for b in (e(p["authors"]), f"({p['year']})" if p.get("year") else "") if b)
    venue = f" <em>{e(p['source'])}</em>." if p["source"] else ""
    if p["type"] == "THESIS":
        venue = " Thesis" + (f", {e(p['source'])}" if p["source"] else "") + "."
    used = [titles[k] for k in p["datasets"] if k in titles]
    data = f'<div class="impact-used">Data: {e("; ".join(used))}</div>' if used else ""
    return f"<li>{who + '. ' if who else ''}{title}.{venue}{data}</li>"


# Click a column heading in the By dataset table to sort by it; click again to reverse.
SORT_SCRIPT = """<script>
(function () {
  document.querySelectorAll('table.impact-datasets').forEach(function (table) {
    var heads = table.querySelectorAll('thead th'), body = table.tBodies[0], cur = -1, dir = 1;
    heads.forEach(function (th, col) {
      var btn = document.createElement('button');
      btn.type = 'button'; btn.className = 'sort-btn'; btn.textContent = th.textContent;
      th.textContent = ''; th.appendChild(btn);
      btn.addEventListener('click', function () {
        var numeric = col >= 2;          // Records, Downloads, Publications, Direct use
        dir = (col === cur) ? -dir : (numeric ? -1 : 1);   // numbers start largest first
        cur = col;
        heads.forEach(function (h) { h.removeAttribute('aria-sort'); });
        th.setAttribute('aria-sort', dir > 0 ? 'ascending' : 'descending');
        var rows = Array.prototype.slice.call(body.rows);
        rows.sort(function (a, b) {
          var x = a.cells[col].textContent.trim(), y = b.cells[col].textContent.trim();
          return dir * (numeric ? parseFloat(x.replace(/,/g, '')) - parseFloat(y.replace(/,/g, ''))
                                : x.localeCompare(y));
        });
        rows.forEach(function (r) { body.appendChild(r); });
      });
    });
  });
})();
</script>"""


def raw(s):
    return "```{=html}\n" + s + "\n```\n"

CARD = ROOT / "images" / "data-impact-card.png"


def social_card(papers, direct, theses, span, per_year, updated):
    """Link-preview image (og:image) for the Data Reuse page: headline numbers
    and the publications-per-year chart, in the site's navy. Needs Pillow; the
    page still builds without it."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        log("Pillow not installed; skipping the preview image")
        return
    W, H, S = 1200, 630, 2                      # draw at 2x, then downsample
    img = Image.new("RGB", (W * S, H * S), "white")
    d = ImageDraw.Draw(img)
    font = lambda w, size: ImageFont.truetype(str(ROOT / "fonts" / f"source-sans-pro-{w}.woff2"), size * S)
    navy, light, grey, ink = "#1F4E79", "#A9C1DA", "#6c757d", "#212529"
    P = 64 * S
    d.text((P, 48 * S), "How my GBIF datasets are used in research", font=font(700, 46), fill=navy)
    d.text((P, 108 * S), f"Datasets from the Community Environmental Health Laboratory and Mohonk Preserve · "
           f"updated {updated.strftime('%B %Y')}", font=font(400, 22), fill=grey)
    # Headline numbers down the left.
    y = 180 * S
    for value, label in ((papers, "publications cite the data"), (direct, "use it directly"),
                         (theses, "student theses")):
        d.text((P, y), f"{value:,}", font=font(700, 72), fill=navy)
        d.text((P, y + 80 * S), label, font=font(400, 24), fill=ink)
        y += 135 * S
    # Publications per year, stacked: direct use (navy) under large analyses (light).
    x0, x1, y0, y1 = 470 * S, (W - 64) * S, 245 * S, (H - 80) * S
    totals = [a + b for a, b in zip(per_year["direct"], per_year["broad"])]
    top, ticks = axis_ticks(max(totals or [1]))
    yy = lambda v: y1 - v * (y1 - y0) / top
    for t in ticks:
        d.line([(x0, yy(t)), (x1, yy(t))], fill="#e3e6ea", width=S)
        d.text((x0 - 10 * S, yy(t)), str(t), font=font(400, 18), fill=grey, anchor="rm")
    slot = (x1 - x0) / max(len(totals), 1)
    bw = min(70 * S, slot * 0.6)
    for i, year in enumerate(span):
        bx = x0 + i * slot + (slot - bw) / 2
        dv, bv = per_year["direct"][i], per_year["broad"][i]
        if dv:
            d.rounded_rectangle([bx, yy(dv), bx + bw, y1], radius=3 * S, fill=navy)
        if bv:
            d.rounded_rectangle([bx, yy(dv + bv), bx + bw, yy(dv) - (2 * S if dv else 0)], radius=3 * S, fill=light)
        d.text((bx + bw / 2, yy(totals[i]) - 8 * S), str(totals[i]), font=font(400, 20), fill=ink, anchor="md")
        label = f"{year}" + (" (to date)" if year == CURRENT_YEAR else "")
        d.text((bx + bw / 2, y1 + 12 * S), label, font=font(400, 18), fill=grey, anchor="mt")
    d.text((x0, y0 - 80 * S), "Publications per year", font=font(700, 24), fill=ink)
    lx = x0 + 260 * S
    for color, name in ((navy, "Direct use"), (light, "Part of a large analysis")):
        d.rounded_rectangle([lx, y0 - 72 * S, lx + 16 * S, y0 - 56 * S], radius=2 * S, fill=color)
        d.text((lx + 24 * S, y0 - 64 * S), name, font=font(400, 20), fill=ink, anchor="lm")
        lx += (24 + 14 * len(name) // 1.6 + 40) * S
    d.text((P, (H - 40) * S), "alexisgarretson.com/data-impact", font=font(400, 20), fill=grey, anchor="lm")
    img.resize((W, H), Image.LANCZOS).save(CARD, optimize=True)


CURRENT_YEAR = dt.date.today().year


def render(data, cfg):
    global CURRENT_YEAR
    papers, datasets = data["papers"], data["datasets"]
    themes = cfg.get("themes") or []
    for d in datasets:
        d["title"] = re.sub(r"\s*-\s*Powered by Anecdata\.org\s*$", "", d["title"])
    titles = {d["key"]: d["title"] for d in datasets}
    for p in papers:
        p["themes"] = themes_for(p, themes)
    updated = dt.date.fromisoformat(data["updated"])
    CURRENT_YEAR = updated.year
    limit = data["settings"]["direct_use_max_datasets"]
    direct = [p for p in papers if p["use"] == "direct"]
    broad = [p for p in papers if p["use"] == "broad"]
    theses = [p for p in papers if p["type"] == "THESIS"]
    journals = {p["source"].strip().lower() for p in papers if p["type"] == "JOURNAL" and p["source"]}
    years = [p["year"] for p in papers if p.get("year")]
    span = range(min(years), max(max(years), CURRENT_YEAR) + 1) if years else range(0)
    pubs = sorted({d["publisher"] for d in datasets})

    tiles = [(len(papers), "publications citing the data"),
             (len(direct), "use the data directly"),
             (len(theses), "student theses")]
    tiles += [(sum(t["name"] in p["themes"] for p in papers), t["name"].lower() + " studies") for t in themes]
    tiles.append((len(journals), "distinct journals"))

    out = [f"*Updated {updated.strftime('%B %-d, %Y')}. "
           f"Covers {len(datasets)} datasets published through {' and '.join(pubs)}.*\n"]
    out.append(raw('<div class="impact-tiles">' + "".join(
        f'<div class="impact-tile"><div class="num">{v:,}</div><div class="lbl">{e(l)}</div></div>'
        for v, l in tiles) + "</div>"))

    per_year = {k: [sum(p["year"] == y and p["use"] == k for p in papers) for y in span]
                for k in ("direct", "broad")}
    theses_year = [sum(p["year"] == y for p in theses) for y in span]
    social_card(len(papers), len(direct), len(theses), list(span), per_year, updated)
    topics = Counter(tp for p in papers for tp in p["topics"]).most_common(10)
    topics = [(TOPIC_NAMES.get(k, k.replace("_", " ").capitalize()), v) for k, v in topics]
    legend = ('<div class="impact-legend"><span><i class="bar-direct"></i>Direct use</span>'
              '<span><i class="bar-broad"></i>Part of a large analysis</span></div>')
    charts = [
        column_chart("All publications per year", list(span),
                     [("bar-direct", "direct use", per_year["direct"]),
                      ("bar-broad", "part of a large analysis", per_year["broad"])],
                     "Publications per year") .replace("</figcaption>", "</figcaption>" + legend, 1),
        column_chart("Student theses per year", list(span),
                     [("bar-thesis", "theses", theses_year)], "Student theses per year"),
        bar_chart("Research topics (GBIF-tagged)", topics, "Research topics tagged by GBIF"),
    ]
    out.append(raw('<div class="impact-charts">' + "".join(charts) + "</div>"))
    year_rows = [[y, per_year["direct"][i], per_year["broad"][i], theses_year[i]] for i, y in enumerate(span)]
    out.append(raw('<details class="impact-table"><summary>Show the numbers as tables</summary>'
                   + table(["Year", "Direct use", "Part of a large analysis", "Theses"], year_rows, "impact-num")
                   + table(["GBIF topic", "Publications"], topics, "impact-num") + "</details>"))
    theme_names = " and ".join(t["name"].lower() for t in themes)
    out.append(f'<p class="impact-source">Source: GBIF literature tracking for these datasets. '
               f'A paper that uses more than one of them is counted once. '
               f'"Direct use" means the paper cites the dataset itself or a GBIF download of '
               f'{limit} datasets or fewer that includes it; the rest cite large downloads, often '
               f'thousands of datasets, where these records are a small part of the whole. '
               f'Topics are tagged by GBIF and a paper can have several. '
               + (f'The {e(theme_names)} {"count comes" if len(themes) == 1 else "counts come"} from keyword rules applied to titles, abstracts '
                  f'and keywords (listed in <code>data/gbif_impact.yml</code>).' if themes else "")
               + "</p>\n")

    out.append("## By dataset {#by-dataset}\n")
    cited = [d for d in datasets if d["papers"]]
    out.append(raw(table(
        ["Dataset", "Publisher", "Records", "Downloads", "Publications", "Direct use"],
        [[f'<a href="https://www.gbif.org/dataset/{d["key"]}">{e(d["title"])}</a>', e(d["publisher"]),
          f'{d["records"]:,}', f'{d["downloads"]:,}', d["papers"], d["direct"]] for d in cited],
        "impact-datasets") + SORT_SCRIPT))
    rest = len(datasets) - len(cited)
    if rest:
        out.append(f"{rest} other datasets have no tracked publications yet.\n")

    out.append("## Publications that use the data directly {#direct}\n")
    out.append(raw('<ul class="impact-papers">' + "".join(paper_li(p, titles) for p in direct) + "</ul>"))
    out.append("## Publications where it is part of a large analysis {#broad}\n")
    out.append(raw(f'<details><summary>Show all {len(broad)}</summary><ul class="impact-papers">'
                   + "".join(paper_li(p, titles) for p in broad) + "</ul></details>"))

    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text("\n".join(out))


def main():
    cfg = yaml.safe_load(CONFIG.read_text())
    old = json.loads(DATA.read_text()) if DATA.exists() else {}
    if "--render" in sys.argv:
        if not old:
            sys.exit("No saved data yet; run without --render first.")
        data = old
    else:
        data = fetch(cfg, old)
        DATA.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    render(data, cfg)


if __name__ == "__main__":
    main()
