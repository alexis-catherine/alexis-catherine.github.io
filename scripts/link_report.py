"""Turn lychee's JSON output into a plain-language GitHub issue body.

Used by .github/workflows/link-check.yml. Usage:
    python3 scripts/link_report.py lychee/out.json report.md
Prints the number of broken links to stdout.
"""

import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SITE_DIR = "_site"


def site_url():
    cfg = yaml.safe_load((ROOT / "_quarto.yml").read_text())
    return cfg["website"]["site-url"].rstrip("/") + "/"


def page_url(page_path, base):
    """_site/news/foo/index.html -> https://site/news/foo/"""
    rel = page_path.split(SITE_DIR + "/", 1)[-1]
    if rel.endswith("index.html"):
        rel = rel[: -len("index.html")]
    return base + rel


def page_name(page_path):
    rel = page_path.split(SITE_DIR + "/", 1)[-1]
    rel = rel.replace("/index.html", "").replace(".html", "")
    if rel in ("", "index"):
        return "Home"
    return rel.replace("-", " ").replace("/", " › ").capitalize()


def explain(status):
    code = status.get("code")
    text = (status.get("text", "") + " " + status.get("details", "")).lower()
    if "cannot find file" in text:
        return ("A page or file on your own site is missing", True)
    if code in (404, 410):
        return ("Page not found: it was removed or moved", True)
    if "dns" in text or "resolve" in text or "no such host" in text:
        return ("That website address no longer exists", True)
    if "timeout" in text or "timed out" in text:
        return ("The other site didn't respond in time (may be temporary)", False)
    if code and 500 <= code < 600:
        return (f"The other site had an error, code {code} (may be temporary)", False)
    if "certificate" in text or "tls" in text or "ssl" in text:
        return ("The other site has a security certificate problem", False)
    if "connect" in text or "network" in text:
        return ("Couldn't connect to the other site (may be temporary)", False)
    if code:
        return (f"The other site answered with error code {code}", True)
    return (status.get("text", "Unknown problem"), False)


def where_in_source(url):
    """Find which source files mention this URL, so it's clear what to edit."""
    if url.startswith("file://"):
        return []
    needle = url.rstrip("/")
    try:
        out = subprocess.run(
            ["git", "grep", "-l", "-F", needle, "--", "*.qmd", "*.yml", "*.md", "*.ejs", "*.html",
             ":(exclude)_generated", ":(exclude)_site"],
            cwd=ROOT, capture_output=True, text=True,
        ).stdout
    except OSError:
        return []
    return [f for f in out.split() if f]


def display_url(url, base):
    if url.startswith("file://"):
        rel = re.sub(r"^.*?/" + SITE_DIR + "/", "", url)
        return base + rel
    return url


def main(json_path, out_path):
    data = json.loads(Path(json_path).read_text())
    errors = data.get("error_map") or data.get("fail_map") or {}
    base = site_url()

    # Group by link, so a broken link in the menu shows up once, not on every page.
    by_url = {}
    for page, items in sorted(errors.items()):
        for item in items:
            url = display_url(item["url"], base)
            entry = by_url.setdefault(url, {"pages": [], "status": item.get("status", {}),
                                            "raw": item["url"]})
            entry["pages"].append(page)

    broken, maybe = [], []
    for url, entry in sorted(by_url.items()):
        reason, definite = explain(entry["status"])
        (broken if definite else maybe).append((url, reason, entry["pages"], where_in_source(entry["raw"])))

    total = len(broken) + len(maybe)
    today = date.today().strftime("%B %-d, %Y")

    lines = [
        f"The monthly link check on **{today}** found **{total}** "
        f"link{'s' if total != 1 else ''} on the website that didn't work.",
        "",
    ]

    def section(title, intro, entries):
        if not entries:
            return
        lines.extend([f"## {title}", "", intro, ""])
        for url, reason, pages, files in entries:
            lines.append(f"- [ ] {url}")
            lines.append(f"  - Problem: {reason}")
            shown = ", ".join(f"[{page_name(p)}]({page_url(p, base)})" for p in pages[:4])
            if len(pages) > 4:
                shown += f" and {len(pages) - 4} more pages"
            lines.append(f"  - Appears on: {shown}")
            if files:
                lines.append("  - Where to edit: " + ", ".join(f"`{f}`" for f in files))
        lines.append("")

    section(
        "Broken links",
        "These almost certainly need fixing: find the new address for each one, or remove the link.",
        broken,
    )
    section(
        "Possibly temporary problems",
        "These may fix themselves. Click each one: if it opens fine, you can ignore it. "
        "If it is still listed next month, it probably needs fixing.",
        maybe,
    )
    lines += [
        "---",
        "**How to fix:** open the file listed under \"Where to edit\" on GitHub, click the pencil icon, "
        "replace or remove the link, and commit. The site rebuilds by itself. "
        "You can also ask Claude to do it by pasting a link to this issue.",
        "",
        "**A link works when you click it?** Some sites block automated checkers. "
        "Add its web address to the `.lycheeignore` file so it is skipped next time.",
        "",
        "This issue updates itself each month and closes itself once every link works.",
    ]
    Path(out_path).write_text("\n".join(lines) + "\n")
    print(total)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
