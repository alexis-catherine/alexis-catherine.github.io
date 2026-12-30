#!/usr/bin/env python3
"""Monthly paper check for publications.yml.

    python3 scripts/paper_watch.py new  REPORT.md   # new papers, published preprints
    python3 scripts/paper_watch.py free REPORT.md   # new free versions of listed papers

Each mode edits publications.yml (and data/paper_watch.yml) in place and writes
a Markdown report. It prints the number of changes, so the workflow
(.github/workflows/paper-watch.yml) knows whether to open a pull request.
Add --dry-run to write only the report.

new:  asks ORCID, OpenAlex and Crossref for works linked to the ORCID iD, and
      PubMed for papers with that ORCID iD. Works not already in
      publications.yml (by DOI, or by a near-identical title) become draft
      entries. If a preprint on the list has been published, its entry moves to
      the journal version and keeps the preprint as its free link. PubMed name
      matches without the ORCID iD are only listed in the report.
free: for each published paper with no open_access, free or pdf field, asks
      OpenAlex and Europe PMC for a legal free copy: the journal's own open
      access, then PubMed Central, then a preprint. Existing fields are never
      changed.

Settings: data/paper_watch.yml. Optional env var OPENALEX_API_KEY.
"""

import datetime as dt
import difflib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
PUBS = ROOT / "publications.yml"
CONFIG = ROOT / "data" / "paper_watch.yml"
UA = {"User-Agent": "personal-academic-site-paper-check/1.0 (GitHub Actions)"}
PREPRINT_PREFIXES = ("10.1101/", "10.64898/", "10.31223/", "10.48550/", "10.21203/",
                     "10.20944/", "10.31219/", "10.32942/", "10.22541/")
SKIP_TYPES = {"dataset", "component", "peer-review", "data-set", "other", "erratum",
              "paratext", "grant", "supplementary-materials", "lecture-speech",
              "conference-abstract", "conference-poster", "review-report"}
NEW_HEADER = "# ---- Added by the monthly paper check: review, then delete this line ----"


# --------------------------------------------------------------------- fetching
def warn(msg):
    # On GitHub Actions this shows as a warning annotation on the run.
    print(("::warning::" if os.environ.get("GITHUB_ACTIONS") else "warning: ") + msg, file=sys.stderr)


def get(url, params=None, headers=None):
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if attempt == 3 or e.code not in (429, 500, 502, 503, 504):
                warn(f"{url} -> HTTP {e.code}")
                return None
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == 3:
                warn(f"{url} -> {e}")
                return None
        time.sleep(3 * (attempt + 1))


def openalex(path, **params):
    if os.environ.get("OPENALEX_API_KEY"):
        params["api_key"] = os.environ["OPENALEX_API_KEY"]
    return get("https://api.openalex.org/" + path, params)


def norm_doi(s):
    s = (s or "").strip().lower()
    s = re.sub(r"^(https?://)?(dx\.)?doi\.org/", "", s)
    s = re.sub(r"^doi:\s*", "", s)
    return s if s.startswith("10.") else ""


def clean(s):
    """Title text without HTML tags or runs of whitespace."""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", s or "")).strip()


def other_version_known(msg, doi, dois):
    """True if the preprint or journal version of this work is already listed."""
    rel = msg.get("relation") or {}
    for k in ("is-preprint-of", "has-preprint", "is-version-of", "has-version"):
        for r in rel.get(k, []):
            if r.get("id-type") == "doi" and norm_doi(r["id"]) in dois:
                return True
    return is_preprint(doi) and published_version(doi) in dois


def norm_title(s):
    s = re.sub(r"<[^>]+>", "", s or "")
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def is_preprint(doi):
    if doi.startswith("10.1101/"):  # Cold Spring Harbor journals share bioRxiv's prefix
        return bool(re.match(r"10\.1101/\d{4}\.\d{2}\.\d{2}\.", doi))
    return doi.startswith(PREPRINT_PREFIXES)


def crossref(doi):
    r = get("https://api.crossref.org/works/" + urllib.parse.quote(doi))
    return r and r.get("message")


# ----------------------------------------------------------- publications.yml
def load():
    text = PUBS.read_text(encoding="utf-8")
    return text, yaml.safe_load(text)


def known(pubs, cfg):
    dois, titles = set(), {}
    for p in pubs:
        for k in ("link", "free"):
            d = norm_doi(p.get(k))
            if d:
                dois.add(d)
        for d in p.get("other_dois") or []:
            dois.add(norm_doi(d))
        titles[norm_title(p["title"])] = p
    dois |= {norm_doi(d) for d in cfg.get("seen") or []}
    return dois, titles


def title_match(title, titles, cutoff=0.88):
    m = difflib.get_close_matches(norm_title(title), list(titles), n=1, cutoff=cutoff)
    return titles[m[0]] if m else None


def q(s):
    return json.dumps(str(s), ensure_ascii=False)


def entry_block(lines, link):
    """Line range [start, end) of the entry whose link is `link`."""
    for i, ln in enumerate(lines):
        if re.match(r"\s+link:\s*", ln) and norm_doi(ln.split("link:", 1)[1]) == norm_doi(link):
            start = i
            while not lines[start].startswith("- "):
                start -= 1
            end = start + 1
            while end < len(lines) and lines[end].startswith("  "):
                end += 1
            return start, end
    return None


def set_fields(lines, link, fields, drop=()):
    """Set or add `key: value` lines in one entry; remove keys in `drop`."""
    rng = entry_block(lines, link)
    if not rng:
        return lines
    start, end = rng
    block = [ln for ln in lines[start:end]
             if not any(re.match(rf"\s+{k}:", ln) for k in drop)]
    at = next((i + 1 for i, ln in enumerate(block) if re.match(r"\s+link:", ln)), len(block))
    for k, v in fields.items():
        new = f"  {k}: {v}"
        for i, ln in enumerate(block):
            if re.match(rf"\s+{k}:", ln):
                block[i] = new
                break
        else:
            block.insert(at, new)
            at += 1
    return lines[:start] + block + lines[end:]


def add_seen(dois):
    text = CONFIG.read_text(encoding="utf-8")
    cfg = yaml.safe_load(text)
    seen = list(cfg.get("seen") or [])
    for d in dois:
        if d not in seen:
            seen.append(d)
    text = re.sub(r"(?ms)^seen:.*\Z", "seen:\n" + "".join(f"  - {q(d)}\n" for d in seen), text)
    CONFIG.write_text(text, encoding="utf-8")


# ----------------------------------------------------------------- formatting
def initials(given):
    parts = re.split(r"[\s.]+", (given or "").replace("-", " -"))
    return " ".join(p[0] + "." if not p.startswith("-") else "-" + p[1] + "." for p in parts if p.strip("-"))


def fmt_authors(authors, orcid):
    names, mine = [], None
    for i, a in enumerate(authors):
        if a.get("family"):
            n = f"{a['family']}, {initials(a.get('given'))}".rstrip(", ")
        else:
            n = a.get("name", "")
        if orcid in (a.get("ORCID") or "") or (a.get("family", "").lower() == "garretson"):
            mine = i
        names.append(n)
    if len(names) <= 20:
        return ", ".join(names), mine
    keep = names[:5]
    if mine is not None and mine >= 5:
        keep += ["…", names[mine]]
    return ", ".join(keep + ["…", names[-1]]), mine


def year_of(msg):
    for k in ("journal-issue", "published-print", "issued", "published-online", "posted", "created"):
        v = msg.get(k)
        if k == "journal-issue":
            v = (v or {}).get("published-print")
        parts = (v or {}).get("date-parts") or [[None]]
        if parts[0] and parts[0][0]:
            return parts[0][0]
    return None


def venue_of(msg, doi):
    if is_preprint(doi) or msg.get("type") == "posted-content":
        inst = (msg.get("institution") or [{}])[0].get("name") or msg.get("publisher", "Preprint")
        return {"10.1101/": "bioRxiv", "10.31223/": "EarthArXiv", "10.48550/": "arXiv"}.get(
            next((p for p in PREPRINT_PREFIXES if doi.startswith(p)), ""), inst)
    v = (msg.get("container-title") or [""])[0]
    vol, iss = msg.get("volume"), msg.get("issue")
    pages = msg.get("page") or msg.get("article-number")
    if vol:
        v += f" {vol}" + (f"({iss})" if iss else "")
    if pages:
        v += f", {pages.replace('-', '–')}"
    return v


def draft_entry(msg, doi, orcid, why):
    authors, mine = fmt_authors(msg.get("author") or [], orcid)
    pre = is_preprint(doi) or msg.get("type") == "posted-content"
    n = len(msg.get("author") or [])
    section = ("In the pipeline" if pre else
               "Consortium contributions" if mine is None or n > 100 else "Genetics and genomics")
    lines = [f"- title: {q(clean((msg.get('title') or ['(no title)'])[0]))}",
             f"  authors: {q(authors)}",
             f"  year: {year_of(msg) or ''}",
             f"  venue: {q(venue_of(msg, doi))}"]
    if pre:
        lines.append('  status: "Preprint"')
    lines += [f"  link: https://doi.org/{doi}", f"  section: {section}", f"  # found by: {why}"]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ new papers
def candidates(cfg):
    """DOI -> how it was found (only works linked to the ORCID iD)."""
    orcid = cfg["orcid"]
    found = {}
    r = get(f"https://pub.orcid.org/v3.0/{orcid}/works", headers={"Accept": "application/json"})
    for g in (r or {}).get("group", []):
        s = (g.get("work-summary") or [{}])[0]
        if (s.get("type") or "").replace("_", "-") in SKIP_TYPES:
            continue
        for e in (g.get("external-ids") or {}).get("external-id", []):
            if e.get("external-id-type") == "doi":
                found.setdefault(norm_doi(e.get("external-id-value")), "ORCID")
    cursor = "*"
    while cursor:
        r = openalex("works", filter=f"author.orcid:{orcid}", per_page=200, cursor=cursor,
                     select="doi,type")
        if not r:
            break
        for w in r.get("results", []):
            if w.get("doi") and w.get("type") not in SKIP_TYPES:
                found.setdefault(norm_doi(w["doi"]), "OpenAlex")
        cursor = r.get("meta", {}).get("next_cursor") if r.get("results") else None
    r = get("https://api.crossref.org/works", {"filter": f"orcid:{orcid}", "rows": 1000,
                                               "select": "DOI,type"})
    for w in ((r or {}).get("message") or {}).get("items", []):
        if w.get("type") not in SKIP_TYPES:
            found.setdefault(norm_doi(w["DOI"]), "Crossref")
    for doi in pubmed_dois(f"{orcid}[auid]"):
        found.setdefault(doi, "PubMed (ORCID)")
    found.pop("", None)
    return found


def pubmed_dois(term, with_affil=False):
    eu = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
    r = get(eu + "esearch.fcgi", {"db": "pubmed", "term": term, "retmode": "json", "retmax": 200})
    ids = ((r or {}).get("esearchresult") or {}).get("idlist", [])
    if not ids:
        return {}
    s = get(eu + "esummary.fcgi", {"db": "pubmed", "id": ",".join(ids), "retmode": "json"}) or {}
    out = {}
    for pmid in ids:
        doc = (s.get("result") or {}).get(pmid) or {}
        doi = next((norm_doi(a["value"]) for a in doc.get("articleids", []) if a.get("idtype") == "doi"), "")
        if doi:
            out[doi] = {"pmid": pmid, "title": doc.get("title", ""), "year": (doc.get("pubdate") or "")[:4]}
    return out


def published_version(doi):
    """DOI of the journal version of a preprint, if any."""
    msg = crossref(doi) or {}
    for rel in (msg.get("relation") or {}).get("is-preprint-of", []):
        if rel.get("id-type") == "doi":
            return norm_doi(rel["id"])
    if doi.startswith(("10.1101/", "10.64898/")):
        for server in ("biorxiv", "medrxiv"):
            r = get(f"https://api.biorxiv.org/details/{server}/{doi}")
            for c in reversed((r or {}).get("collection", [])):
                if norm_doi(c.get("published")):
                    return norm_doi(c["published"])
    # OpenAlex often merges a preprint into its journal version.
    w = openalex("works/doi:" + doi, select="doi") or {}
    merged = norm_doi(w.get("doi"))
    if merged and merged != doi and not is_preprint(merged):
        return merged
    return ""


def run_new(cfg, dry):
    text, pubs = load()
    dois, titles = known(pubs, cfg)
    orcid, report, drafts, moved, seen = cfg["orcid"], [], [], [], []
    min_year = dt.date.today().year - int(cfg.get("years_back", 2))
    lines = text.splitlines()

    # 1. Preprints on the list that now have a journal version.
    for p in pubs:
        link = norm_doi(p.get("link"))
        if not link or not is_preprint(link):
            continue
        pub = published_version(link)
        if not pub or pub in dois:
            continue
        msg = crossref(pub)
        if not msg:
            continue
        fields = {"link": f"https://doi.org/{pub}", "venue": q(venue_of(msg, pub)),
                  "year": year_of(msg) or p.get("year"), "section": "Genetics and genomics",
                  "free": f"https://doi.org/{link}",
                  "free_label": q("Free preprint (" + p.get("venue", "preprint") + ")")}
        lines = set_fields(lines, p["link"], fields, drop=("status", "selected_status"))
        moved.append(f"- **{p['title']}** is now published in *{venue_of(msg, pub)}* "
                     f"([{pub}](https://doi.org/{pub})). The entry now links the journal version, "
                     "keeps the preprint as its free version, and moved to *Genetics and genomics* "
                     "(change the section if it belongs elsewhere).")
        dois.add(pub)

    # 2. Works linked to the ORCID iD that aren't on the list.
    for doi, why in sorted(candidates(cfg).items()):
        if doi in dois:
            continue
        msg = crossref(doi)
        if not msg or msg.get("type") in SKIP_TYPES or (year_of(msg) or 0) < min_year:
            continue
        title = clean((msg.get("title") or [""])[0])
        if title_match(title, titles) or other_version_known(msg, doi, dois):
            continue
        drafts.append(draft_entry(msg, doi, orcid, why))
        seen.append(doi)
        dois.add(doi)
        report.append(f"- **{title}** ({venue_of(msg, doi)}, {year_of(msg)}), "
                      f"[{doi}](https://doi.org/{doi}), found by {why}")

    # 3. PubMed name matches without the ORCID iD: report only.
    aff = " OR ".join(f'"{a}"[ad]' for a in cfg.get("affiliations", []))
    maybe = []
    for doi, d in pubmed_dois(f'{cfg["pubmed_name"]}[au] AND ({aff}) AND {min_year}:3000[dp]').items():
        if (doi not in dois and not title_match(d["title"], titles)
                and not (is_preprint(doi) and published_version(doi) in dois)):
            maybe.append(f"- {d['title']} ({d['year']}), [PubMed {d['pmid']}]"
                         f"(https://pubmed.ncbi.nlm.nih.gov/{d['pmid']}/)")

    changes = len(drafts) + len(moved)
    if drafts:
        block = NEW_HEADER + "\n" + "\n".join(drafts)
        first = next(i for i, ln in enumerate(lines) if ln.startswith("# ----"))
        lines = lines[:first] + block.rstrip("\n").splitlines() + [""] + lines[first:]
    if changes and not dry:
        PUBS.write_text("\n".join(lines) + "\n", encoding="utf-8")
        if seen:
            add_seen(seen)

    out = []
    if drafts:
        out += ["### New papers", "",
                "These are linked to your ORCID iD but aren't on your site yet. Each one is a draft "
                "entry at the top of `publications.yml`. Before merging, check the section, the "
                "author list (add `*` for student co-authors) and `selected:`. Delete any entry you "
                "don't want; it won't be proposed again.", ""] + report + [""]
    if moved:
        out += ["### Preprints that are now published", ""] + moved + [""]
    if maybe:
        out += ["### Possible matches to check", "",
                "PubMed found these under your name and a past affiliation, without your ORCID iD. "
                "They were **not** added. If one is yours, add it by hand (and claim it on ORCID).",
                ""] + maybe + [""]
    return changes, "\n".join(out) or "No new papers this month."


# --------------------------------------------------------------- free versions
def free_copy(doi):
    """(fields, note) for the best legal free copy of a published paper, or None."""
    w = openalex("works/doi:" + doi, select="open_access,primary_location,locations,ids") or {}
    oa = (w.get("open_access") or {}).get("oa_status")
    prim = w.get("primary_location") or {}
    if oa in ("gold", "diamond", "hybrid") and prim.get("is_oa"):
        return {"open_access": "true"}, "free to read at the journal"
    e = get("https://www.ebi.ac.uk/europepmc/webservices/rest/search",
            {"query": f'DOI:"{doi}"', "format": "json", "resultType": "lite"}) or {}
    hit = next(iter((e.get("resultList") or {}).get("result", [])), {})
    pmcid = hit.get("pmcid") or (w.get("ids") or {}).get("pmcid", "").rsplit("/", 1)[-1]
    if pmcid and not pmcid.upper().startswith("PMC"):
        pmcid = "PMC" + pmcid
    if pmcid and (hit.get("inPMC") == "Y" or hit.get("isOpenAccess") == "Y" or not hit):
        return ({"free": f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/",
                 "free_label": q("Free full text (PubMed Central)")}, "free copy in PubMed Central")
    for loc in w.get("locations") or []:
        src = (loc.get("source") or {}).get("display_name") or ""
        url = loc.get("landing_page_url") or ""
        if loc.get("is_oa") and loc.get("version") == "submittedVersion" and is_preprint(norm_doi(url)):
            name = re.sub(r"\s*\(.*\)", "", src) or "preprint"
            return ({"free": f"https://doi.org/{norm_doi(url)}", "free_label": q(f"Free preprint ({name})")},
                    f"preprint on {name}")
    return None


def run_free(cfg, dry):
    text, pubs = load()
    lines, report = text.splitlines(), []
    for p in pubs:
        doi = norm_doi(p.get("link"))
        if (not doi or is_preprint(doi) or p.get("section") == "In the pipeline"
                or any(p.get(k) for k in ("open_access", "free", "pdf"))):
            continue
        found = free_copy(doi)
        if found:
            fields, note = found
            lines = set_fields(lines, p["link"], fields)
            report.append(f"- **{p['title']}** ({p.get('year')}): {note}")
    if report and not dry:
        PUBS.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if not report:
        return 0, "No new free versions this month."
    return len(report), "\n".join(
        ["### New free versions", "",
         "Each paper below now has a legal free copy, so its Publications entry gets an "
         "\"Open access\" tag or a free-version link.", ""] + report + [""])


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) != 2 or args[0] not in ("new", "free"):
        sys.exit(__doc__)
    cfg = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    n, report = (run_new if args[0] == "new" else run_free)(cfg, "--dry-run" in sys.argv)
    Path(args[1]).write_text(report + "\n", encoding="utf-8")
    print(n)


if __name__ == "__main__":
    main()
