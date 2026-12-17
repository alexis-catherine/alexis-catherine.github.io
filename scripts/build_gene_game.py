"""Build the data files for the gene game (gene-game.qmd).

Writes these files to gene-game/data/:
  genes.json     approved HGNC symbols, plus alias/previous symbols that point
                 to exactly one approved symbol (so "P53" counts as TP53), plus
                 MGI mouse symbols: mapped to their human ortholog when there is
                 exactly one (so Trp53 counts as TP53), otherwise kept as
                 mouse-only genes that score but aren't used for enrichment
  go_bp.json     GO biological process gene sets (annotations propagated up
                 is_a/part_of, sets of 10-500 genes)
  diseases.json  HPO gene-disease links (OMIM + Orphanet), diseases with 3-500
                 genes
  symbols.txt    approved HGNC symbols and mouse-only MGI symbols, one per line (the leaderboard worker checks
                 submitted genes against it)

These only need rebuilding once in a while. Run with a folder holding the
downloaded source files:

  python3 scripts/build_gene_game.py /path/to/downloads

Sources (download these into that folder):
  hgnc_complete_set.txt  https://storage.googleapis.com/public-download-files/hgnc/tsv/tsv/hgnc_complete_set.txt
  goa_human.gaf.gz       http://release.geneontology.org/<release>/annotations/goa_human.gaf.gz
  go-basic.obo           http://release.geneontology.org/<release>/ontology/go-basic.obo
  genes_to_disease.txt   https://github.com/obophenotype/human-phenotype-ontology/releases/latest/download/genes_to_disease.txt
  phenotype.hpoa         https://github.com/obophenotype/human-phenotype-ontology/releases/latest/download/phenotype.hpoa
  mgi.gpi.gz             http://release.geneontology.org/<release>/annotations/mgi.gpi.gz
  human_mouse_hcop_fifteen_column.txt.gz
                         https://storage.googleapis.com/public-download-files/hcop/human_mouse_hcop_fifteen_column.txt.gz
"""
import csv
import gzip
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "gene-game" / "data"

GO_MIN, GO_MAX = 10, 500
DIS_MIN, DIS_MAX = 3, 500
HCOP_MIN_SUPPORT = 3  # ortholog pairs backed by at least this many resources


def read_hgnc(path):
    symbols = []
    alias_targets = defaultdict(set)
    with open(path, encoding="utf-8") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            if row["status"] != "Approved":
                continue
            sym = row["symbol"]
            symbols.append(sym)
            for col in ("alias_symbol", "prev_symbol"):
                for a in row[col].split("|"):
                    a = a.strip().strip('"')
                    if a:
                        alias_targets[a.upper()].add(sym)
    symbols.sort()
    approved_upper = {s.upper() for s in symbols}
    index = {s: i for i, s in enumerate(symbols)}
    aliases = {
        a: index[next(iter(t))]
        for a, t in sorted(alias_targets.items())
        if len(t) == 1 and a not in approved_upper and re.fullmatch(r"[A-Z0-9][A-Z0-9@.\-_/]*", a)
    }
    return symbols, index, aliases


def read_mouse(src, index):
    """Return (mouse symbols mapped to a human gene id, mouse-only symbols).

    Mouse symbols come from MGI (via the GO gene product file) and HCOP.
    A mouse gene maps to a human gene when HCOP gives exactly one human
    ortholog backed by HCOP_MIN_SUPPORT or more resources.
    """
    mouse = set()
    with gzip.open(src / "mgi.gpi.gz", "rt", encoding="utf-8") as f:
        for line in f:
            if not line.startswith("!"):
                c = line.split("\t")
                if len(c) > 2 and c[0].startswith("MGI:"):
                    mouse.add(c[1])
    partners = defaultdict(set)
    with gzip.open(src / "human_mouse_hcop_fifteen_column.txt.gz", "rt", encoding="utf-8") as f:
        next(f)
        for line in f:
            c = line.rstrip("\n").split("\t")
            msym, hsym, support = c[11], c[4], c[14]
            if msym == "-" or not c[9].startswith("MGI:"):
                continue
            mouse.add(msym)
            if hsym in index and len(support.split(",")) >= HCOP_MIN_SUPPORT:
                partners[msym].add(index[hsym])
    upper_human = {s.upper() for s in index}
    mapped, only = {}, []
    for m in sorted(mouse):
        if m.upper() in upper_human:
            continue  # same symbol as a human gene, e.g. Brca1/BRCA1
        if len(partners[m]) == 1:
            mapped[m] = next(iter(partners[m]))
        else:
            only.append(m)
    return mapped, only


def read_obo(path):
    """Return {id: name}, {id: set(parents)} for biological_process terms."""
    names, parents, ns = {}, defaultdict(set), {}
    term = None
    obsolete = set()
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if line == "[Term]":
                term = {}
                continue
            if line.startswith("[") and line.endswith("]"):
                term = None
                continue
            if term is None or ": " not in line:
                continue
            key, val = line.split(": ", 1)
            if key == "id":
                term["id"] = val
            elif key == "name":
                names[term["id"]] = val
            elif key == "namespace":
                ns[term["id"]] = val
            elif key == "is_obsolete" and val == "true":
                obsolete.add(term["id"])
            elif key == "is_a":
                parents[term["id"]].add(val.split(" ")[0])
            elif key == "relationship" and val.startswith("part_of "):
                parents[term["id"]].add(val.split(" ")[1])
    keep = {t for t, n in ns.items() if n == "biological_process" and t not in obsolete}
    return {t: names[t] for t in keep}, {t: parents[t] & keep for t in keep}


def ancestors(term, parents, memo):
    if term in memo:
        return memo[term]
    out = {term}
    for p in parents.get(term, ()):
        out |= ancestors(p, parents, memo)
    memo[term] = out
    return out


def build_go(src, index, upper_index):
    names, parents = read_obo(src / "go-basic.obo")
    direct = defaultdict(set)
    with gzip.open(src / "goa_human.gaf.gz", "rt", encoding="utf-8") as f:
        for line in f:
            if line.startswith("!"):
                continue
            c = line.rstrip("\n").split("\t")
            if len(c) < 15 or c[8] != "P" or "NOT" in c[3] or c[6] == "ND":
                continue
            gi = index.get(c[2], upper_index.get(c[2].upper()))
            if gi is not None and c[4] in names:
                direct[gi].add(c[4])
    memo = {}
    sets = defaultdict(set)
    for gi, terms in direct.items():
        for t in terms:
            for a in ancestors(t, parents, memo):
                sets[a].add(gi)
    roots = {"GO:0008150"}
    terms = [
        [t, names[t], sorted(g)]
        for t, g in sorted(sets.items())
        if GO_MIN <= len(g) <= GO_MAX and t not in roots
    ]
    return {"source": "Gene Ontology biological process", "sets": terms}


def build_diseases(src, index):
    names = {}
    with open(src / "phenotype.hpoa", encoding="utf-8") as f:
        for line in f:
            if line.startswith("#") or line.startswith("database_id"):
                continue
            c = line.split("\t")
            names.setdefault(c[0], c[1])
    sets = defaultdict(set)
    with open(src / "genes_to_disease.txt", encoding="utf-8") as f:
        next(f)
        for line in f:
            c = line.rstrip("\n").split("\t")
            gi = index.get(c[1])
            if gi is not None and c[3] in names:
                sets[c[3]].add(gi)
    seen = set()
    terms = []
    # Orphanet first: its entries group genes under one disease name.
    for d, g in sorted(sets.items(), key=lambda kv: (not kv[0].startswith("ORPHA"), kv[0])):
        key = (names[d].lower(), tuple(sorted(g)))
        if not (DIS_MIN <= len(g) <= DIS_MAX) or key in seen:
            continue
        seen.add(key)
        terms.append([d, names[d], sorted(g)])
    return {"source": "HPO gene-disease links (OMIM, Orphanet)", "sets": terms}


def main():
    src = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    symbols, index, aliases = read_hgnc(src / "hgnc_complete_set.txt")
    upper_index = {s.upper(): i for s, i in index.items()}
    OUT.mkdir(parents=True, exist_ok=True)
    dump = lambda name, obj: (OUT / name).write_text(json.dumps(obj, separators=(",", ":")), encoding="utf-8")
    mouse_mapped, mouse_only = read_mouse(src, index)
    dump("genes.json", {
        "symbols": symbols,
        "aliases": aliases,
        "mouse": mouse_mapped,      # mouse symbol -> human gene id
        "mouse_only": mouse_only,   # mouse genes without one human ortholog
    })
    # Plain list for the leaderboard worker to check submissions against.
    (OUT / "symbols.txt").write_text("\n".join(symbols + mouse_only) + "\n", encoding="utf-8")
    go = build_go(src, index, upper_index)
    dump("go_bp.json", go)
    dis = build_diseases(src, index)
    dump("diseases.json", dis)
    print(f"{len(symbols)} symbols, {len(aliases)} aliases, {len(mouse_mapped)} mouse mapped, {len(mouse_only)} mouse only, {len(go['sets'])} GO sets, {len(dis['sets'])} disease sets")


if __name__ == "__main__":
    main()
