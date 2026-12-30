#!/usr/bin/env python3
"""Generate the CV (LaTeX PDF source) and website snippets from data/cv.yml and
publications.yml. Quarto runs this automatically before every render
(see `pre-render` in _quarto.yml); you never need to edit the generated files."""
import datetime as dt, json, os, re, sys
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
cv = yaml.safe_load(open(os.path.join(ROOT, "data", "cv.yml"), encoding="utf-8"))
pubs = yaml.safe_load(open(os.path.join(ROOT, "publications.yml"), encoding="utf-8"))
GEN = os.path.join(ROOT, "_generated")
os.makedirs(GEN, exist_ok=True)
ME = re.compile(r"(Garretson,? A\.(?: ?C\.)?)")

def write(path, text):
    full = os.path.join(ROOT, path)
    old = open(full, encoding="utf-8").read() if os.path.exists(full) else None
    if old != text:  # avoid touching files that did not change
        open(full, "w", encoding="utf-8").write(text)

# ---------------------------------------------------------------- LaTeX helpers
TEX = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#",
       "_": r"\_", "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}", "^": r"\^{}",
       "†": r"\textsuperscript{\dag}", "…": r"\ldots{}", "–": "--", "—": "---"}
def tex(s):
    s = "".join(TEX.get(c, c) for c in str(s or ""))
    s = re.sub(r'"([^"]*)"', r"``\1''", s)
    return s
def me_tex(s):
    return ME.sub(lambda m: r"\textbf{" + m.group(1) + "}", tex(s))
def link_tex(url, label=None):
    return r"\href{%s}{%s}" % (url.replace("%", r"\%").replace("#", r"\#"), tex(label or url))
def end(s):
    """Add a final period unless the text already ends with one."""
    s = s.rstrip()
    return s if s.rstrip("}").endswith((".", "?", "!")) else s + "."

def short_link(url):
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", url)
    if doi != url:
        return link_tex(url, "doi:" + doi)
    return link_tex(url, re.sub(r"^https?://(www\.)?", "", url))

def item(years, body):
    return r"\cvitem{%s}{%s}" % (tex(years), body)

def pub_tex(p):
    parts = [end(me_tex(p.get("authors", ""))),
             r"(%s)." % p["year"] if p.get("year") else "",
             end(tex(p["title"])),
             r"\textit{%s}" % end(tex(p["venue"])) if p.get("venue") else ""]
    if p.get("status") and p["status"] != "Preprint":
        parts.append(r"\textsc{%s}." % tex(p["status"].lower()))
    if p.get("link"):
        doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", p["link"])
        label = "doi:" + doi if doi != p["link"] else re.sub(r"^https?://(www\.)?([^/]+).*", r"\2", p["link"])
        parts.append(link_tex(p["link"], label))
    return " ".join(x for x in parts if x)

def by_section(name):
    return sorted([p for p in pubs if p.get("section") == name], key=lambda p: -int(p.get("year") or 0))

# ---------------------------------------------------------------- open-data numbers
def open_data():
    """Counts behind the open-data line on the home page and the CV, read from
    the data that the monthly "data reuse update" job saves. Uses the same
    counts as the Data reuse and My observations pages. The two publication
    counts are kept apart (never added) because a paper can be in both."""
    try:
        gbif = json.load(open(os.path.join(ROOT, "data", "gbif_impact.json"), encoding="utf-8"))
        recs = json.load(open(os.path.join(ROOT, "data", "my_records.json"), encoding="utf-8"))
    except FileNotFoundError:
        return None
    observer = {a["id"] for a in recs["accounts"] if a.get("role", "observer") == "observer"}
    return {"datasets": len(gbif["datasets"]),
            "dataset_pubs": len(gbif["papers"]),
            "record_pubs": sum(1 for p in recs["papers"] if observer & set(p["use"])),
            "as_of": max(dt.date.fromisoformat(gbif["updated"]), dt.date.fromisoformat(recs["updated"]))}

OPEN = open_data()

# ---------------------------------------------------------------- the CV
L = []
A = L.append
A(r"\cvheader{%s}{%s}{%s}{%s}{%s}{%s}" % (tex(cv["name"]), tex(cv["headline"]), tex(cv["email"]),
    tex(cv["website"]), tex(cv["orcid"]), tex(cv["github"])))

A(r"\cvsection{Current Research}")
A(tex(cv["current_research"]) + r"\par")

A(r"\cvsection{Employment}")
for e in cv["employment"]:
    A(item(e["years"], r"\textbf{%s}\\ %s%s" % (tex(e["title"]), tex(e["org"]),
          (r"\\ \small " + tex(e["detail"])) if e.get("detail") else "")))

degrees = [e for e in cv["education"] if e.get("type") != "training"]
training = [e for e in cv["education"] if e.get("type") == "training"]
A(r"\cvsection{Education}")
for e in degrees:
    # Advisor, committee and thesis each go on their own line.
    detail = tex(e.get("detail"))
    for label in ("Advisor:", "Committee:", "Thesis:"):
        detail = detail.replace(" " + label, "\\\\ " + label)
    A(item(e["years"], r"\textbf{%s}\\ %s%s" % (tex(e["title"]), tex(e["org"]),
          (r"\\ \small " + detail) if detail else "")))
A(r"\cvsection{External Study and Training}")
for e in training:
    A(item(e["years"], r"\textbf{%s}\\ %s%s" % (tex(e["title"]), tex(e["org"]),
          (r"\\ \small " + tex(e["detail"])) if e.get("detail") else "")))
A(r"\cvnote{Additional study: %s}" % tex(cv["external_study"]))

A(r"\cvsection{Grants and Fellowships}")
for e in cv["funding"]:
    A(item(e["years"], r"\textbf{%s}\\ %s" % (tex(e["title"]), tex(e["org"]))))

A(r"\cvsection{Publications}")
A(r"\cvnote{\textbf{Bold}: me. *: student co-author.}")
groups = [("Preprints and manuscripts under review", "In the pipeline"),
          ("Genetics and genomics", "Genetics and genomics"),
          ("Consortium and community contributions", "Consortium contributions"),
          ("Other peer-reviewed publications", "Earlier work and collaborations")]
first = True
for label, sec in groups:
    ps = by_section(sec)
    if not ps: continue
    A(r"\cvsubsection{%s}" % tex(label))
    A(r"\begin{enumerate}[%s]" % ("label=\\arabic*., series=pubs" if first else "resume*=pubs"))
    first = False
    for p in ps:
        A(r"\item " + pub_tex(p))
    A(r"\end{enumerate}")

A(r"\cvsection{Software and Methods}")
for s in cv["software"]:
    A(r"\cvplain{%s}" % (r"\textbf{%s}. %s %s %s" % (tex(s["name"]), tex(s["description"]), me_tex(s.get("ref", "")),
          short_link(s["link"]) if s.get("link") else "")))

A(r"\cvsection{Awards and Honors}")
for g in cv["awards"]:
    A(item(g["year"], r"\\ ".join(tex(i) for i in g["items"])))
A(r"\cvnote{%s}" % tex(cv["earlier_awards"]))

A(r"\cvsection{Presentations}")
A(r"\cvnote{\dag: presenting author, if not me. *: student.}")
A(r"\cvsubsection{Session chair}")
for s in cv["session_chair"]:
    A(r"\cvplain{%s}" % tex(s))
for label, key in [("Invited and contributed talks", "talks"), ("Posters", "posters")]:
    A(r"\cvsubsection{%s}" % label)
    A(r"\begin{enumerate}[label=\arabic*.]")
    for t in cv[key]:
        A(r"\item %s %s \textit{%s} %s" % (end(me_tex(t["authors"])), end(tex(t["title"])), end(tex(t["venue"])), end(tex(t["date"]))))
    A(r"\end{enumerate}")
A(r"\cvnote{%s}" % tex(cv["earlier_presentations"]))

A(r"\cvsection{Teaching}")
for t in cv["teaching"]["current"] + cv["teaching"]["previous"]:
    A(item(t["years"], r"\textbf{%s}\\ %s%s" % (tex(t["title"]), tex(t["org"]),
          (r"\\ \small " + tex(t["detail"])) if t.get("detail") else "")))
A(r"\cvsubsection{Published lesson plans and curricula}")
A(r"\begin{enumerate}[label=\arabic*.]")
for c in cv["curricula"]:
    A(r"\item " + me_tex(c))
A(r"\end{enumerate}")

A(r"\cvsection{Mentoring}")
for m in cv["mentoring"]:
    A(item(m["when"], r"\textbf{%s}\\ \small %s" % (tex(m["who"]), tex(m["what"]))))

A(r"\cvsection{Service}")
for s in cv["service"]:
    A(item(s["years"], tex(s["item"])))
if OPEN:
    A(r"\cvsection{Open Data}")
    A(r"\cvplain{%s}" % tex(
        "The %(datasets)d biodiversity datasets I curated have been used in %(dataset_pubs)s publications, "
        "and my own iNaturalist and eBird records in %(record_pubs)s (as of %(date)s)."
        % dict(OPEN, dataset_pubs=f"{OPEN['dataset_pubs']:,}", record_pubs=f"{OPEN['record_pubs']:,}",
               date=OPEN["as_of"].strftime("%B %Y"))))

A(r"\cvsection{Additional Fellowships and Scholarships}")
A(r"{\small %s\par}" % ("; ".join(
    "%s (%s)" % (tex(i.split(", ")[0]), g["year"]) for g in cv["other_fellowships"] for i in g["items"]) + "."))
if cv.get("earlier_fellowships"):
    A(r"\cvnote{%s}" % tex(cv["earlier_fellowships"]))

A(r"\cvsection{Professional Development}")
for s in cv["professional_development"]:
    A(item(s["years"], tex(s["item"])))

# Data packages are left off the PDF CV (Alexis's choice, Dec 2026); they are
# listed on the website's Data packages page (scripts/data_catalog.py).

body = "\n\n".join(L)
qmd = """---
# GENERATED by scripts/build_cv.py from data/cv.yml and publications.yml. Do not edit.
format:
  pdf:
    pdf-engine: pdflatex
    documentclass: article
    fontsize: 10pt
    geometry: [margin=0.85in, top=0.8in, bottom=0.9in]
    include-in-header: ../_cv/cv-preamble.tex
    output-file: Garretson_CV.pdf
    toc: false
    number-sections: false
    keep-tex: false
---

```{=latex}
%s
```
""" % body
write("files/Garretson_CV.qmd", qmd)

# ---------------------------------------------------------------- website snippets
def md_years(y): return "**%s**" % (y.replace("–", "–present") if y.endswith("–") else y)

def lines(entries, fmt):
    return "\\\n".join(fmt(e) for e in entries) + "\n"

write("_generated/positions.md", lines(cv["employment"], lambda e: "%s · %s, %s" % (md_years(e["years"]), e["title"], e["org"])))
write("_generated/education.md", lines([e for e in cv["education"] if e.get("type") != "training"],
      lambda e: "%s · %s, %s" % (md_years(e["years"]), e["title"].replace(", cum laude with Honors in the Major", ""), e["org"].split(",")[0] if "Mason" in e["org"] else e["org"])))
write("_generated/funding.md", lines(cv["funding"], lambda e: "%s · %s" % (md_years(e["years"]), e.get("web_title", e["title"]))))

t = ["## Current\n"]
for e in cv["teaching"]["current"]:
    t.append("**%s**, %s (%s)\\\n%s\n" % (e["title"], e["org"], e["years"].replace("–", "–present") if e["years"].endswith("–") else e["years"], e.get("detail", "")))
t.append("## Previous teaching\n")
t.append("\\\n".join("**%s**, %s (%s)" % (e["title"], e["org"], e["years"]) for e in cv["teaching"]["previous"]) + "\n")
t.append("## Mentoring\n")
for m in cv["mentoring"]:
    t.append("- **%s** (%s). %s" % (m.get("role", m["who"]), m["when"], m["what"].strip()))
t.append("\n## Published curricula\n")
t += ["- " + c for c in cv["curricula"]]
write("_generated/teaching.md", "\n".join(t) + "\n")

def pres_md(t):
    authors = t["authors"].replace("*", "\\*")
    authors = ME.sub(lambda m: "**" + m.group(1) + "**", authors)
    return "- **%s**\\\n  %s · *%s* · %s" % (t["title"].rstrip("."), authors, t["venue"], t["date"])

k = ["**Bold**: me. †: presenting author, if not me. \\*: student.\n", "## Talks\n"]
k += [pres_md(t) for t in cv["talks"]]
k += ["", "## Session chair\n"] + ["- " + s for s in cv["session_chair"]]
k += ["", "## Posters\n"] + [pres_md(t) for t in cv["posters"]]
k += ["", "## Earlier presentations\n", cv["earlier_presentations"].strip()]
write("_generated/talks.md", "\n".join(k) + "\n")

def pub_md(p):
    authors = p.get("authors", "").replace("*", "\\*")
    authors = ME.sub(lambda m: "**" + m.group(1) + "**", authors)
    title = "[%s](%s)" % (p["title"], p["link"]) if p.get("link") else p["title"]
    status = " · %s" % p["status"] if p.get("status") and p["status"] != "Preprint" else ""
    return "- %s (%s). %s. *%s*%s." % (authors, p.get("year", ""), title, p.get("venue", ""), status)

sel = sorted([p for p in pubs if p.get("selected")], key=lambda p: -int(p.get("year") or 0))
write("_generated/selected-pubs.md", "\n".join(pub_md(p) for p in sel) + "\n")

if OPEN:
    write("_generated/open-data.md",
          "**Open data:** I am committed to the facilitation and stewardship of open data resources. "
          "The %d biodiversity datasets I curated have been used in %s publications, "
          "and my own iNaturalist and eBird records in %s. [Data reuse](data-impact.qmd) · "
          "[Citizen science observations](my-records.qmd)\n"
          % (OPEN["datasets"], f"{OPEN['dataset_pubs']:,}", f"{OPEN['record_pubs']:,}"))

print("build_cv: wrote files/Garretson_CV.qmd and _generated/*.md")
