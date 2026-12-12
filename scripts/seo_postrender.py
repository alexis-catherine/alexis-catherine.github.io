#!/usr/bin/env python3
"""Post-render search-engine fixes for the Quarto site.

Runs after `quarto render` (see post-render in _quarto.yml) and edits _site/:

1. Adds <link rel="canonical"> to every page, using clean URLs
   (https://.../ instead of .../index.html), and copies description-meta
   into the link-preview description.
2. Rewrites sitemap.xml to use the same clean URLs.
3. Writes redirect pages for old Hugo URLs listed in data/redirects.yml, and
   lower-case copies of the /post/<Name>/ aliases (Hugo served lower case).
4. Copies the CV to old PDF paths that are still linked from elsewhere.
"""

import os
import re
import shutil
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / os.environ.get("QUARTO_PROJECT_OUTPUT_DIR", "_site")
BASE = "https://alexis-catherine.github.io/"
OLD_CV_PATHS = ["uploads/Garretson_CV.pdf", "uploads/resume.pdf"]

REDIRECT_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Redirecting</title>
  <link rel="canonical" href="{url}">
  <meta name="robots" content="noindex">
  <meta http-equiv="refresh" content="0; url={url}">
  <script>window.location.replace("{url}" + window.location.hash);</script>
</head>
<body>
  <p>This page has moved to <a href="{url}">{url}</a>.</p>
</body>
</html>
"""


def clean_url(rel: str) -> str:
    """Site-relative file path -> absolute URL without a trailing index.html."""
    rel = rel.replace(os.sep, "/")
    if rel == "index.html":
        rel = ""
    elif rel.endswith("/index.html"):
        rel = rel[: -len("index.html")]
    return BASE + rel


def is_redirect_page(html: str) -> bool:
    return "<title>Redirect" in html[:600]


def match_share_description(html: str) -> str:
    """Use a page's description-meta for link previews too.

    Quarto fills og:description and twitter:description from `description`
    only, so pages that set description-meta otherwise show the site-wide text.
    """
    m = re.search(r'<meta name="description" content="([^"]*)">', html)
    if not m:
        return html
    for prop in ('property="og:description"', 'name="twitter:description"'):
        html = re.sub(
            rf'<meta {prop} content="[^"]*">',
            lambda _: f'<meta {prop} content="{m.group(1)}">',
            html,
        )
    return html


def add_canonical_tags() -> None:
    for path in SITE.rglob("*.html"):
        rel = str(path.relative_to(SITE))
        if rel.startswith("site_libs"):
            continue
        html = path.read_text(encoding="utf-8")
        if is_redirect_page(html) or "</head>" not in html:
            continue  # skips redirects and verification files like google*.html
        html = match_share_description(html)
        if rel == "404.html":
            tag = '<meta name="robots" content="noindex">\n'
        elif 'rel="canonical"' in html:
            tag = ""
        else:
            tag = f'<link rel="canonical" href="{clean_url(rel)}">\n'
        html = html.replace("</head>", tag + "</head>", 1)
        path.write_text(html, encoding="utf-8")


def clean_sitemap() -> None:
    sitemap = SITE / "sitemap.xml"
    if not sitemap.exists():
        return
    xml = sitemap.read_text(encoding="utf-8")
    xml = re.sub(r"<loc>([^<]*?)index\.html</loc>", r"<loc>\1</loc>", xml)
    # The CV is published as a PDF; drop any HTML build of it.
    xml = re.sub(
        r"\s*<url>\s*<loc>[^<]*files/Garretson_CV\.html</loc>.*?</url>", "", xml,
        flags=re.S,
    )
    sitemap.write_text(xml, encoding="utf-8")


def write_redirect(old_path: str, target: str) -> None:
    old_dir = SITE / old_path.strip("/")
    page = old_dir / "index.html"
    if page.exists() and not is_redirect_page(page.read_text(encoding="utf-8")):
        return  # never overwrite a real page
    url = target if target.startswith("http") else BASE + target.lstrip("/")
    old_dir.mkdir(parents=True, exist_ok=True)
    page.write_text(REDIRECT_TEMPLATE.format(url=url), encoding="utf-8")


def hugo_slug(name: str) -> str:
    return name.replace("%20", " ").strip().lower().replace(" ", "-")


def lowercase_post_aliases() -> None:
    post_dir = SITE / "post"
    if not post_dir.is_dir():
        return
    for alias in post_dir.iterdir():
        page = alias / "index.html"
        if not page.is_file():
            continue
        html = page.read_text(encoding="utf-8")
        m = re.search(r'var redirects = \{"":"([^"]+)"\}', html)
        if not m:
            continue
        # Quarto writes a relative target such as ../../news/x/index.html
        target = (alias / m.group(1)).resolve().relative_to(SITE.resolve())
        target_url = clean_url(str(target))
        slug = hugo_slug(alias.name)
        if slug != alias.name:
            write_redirect(f"post/{slug}", target_url)
        # Upgrade Quarto's script-only stub to one crawlers follow too.
        write_redirect(f"post/{alias.name}", target_url)


def apply_redirect_file() -> None:
    data = yaml.safe_load((ROOT / "data" / "redirects.yml").read_text()) or {}
    for old, new in data.items():
        write_redirect(old, new)


def copy_old_cv_paths() -> None:
    cv = SITE / "files" / "Garretson_CV.pdf"
    if not cv.exists():
        return
    for rel in OLD_CV_PATHS:
        dest = SITE / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(cv, dest)


if __name__ == "__main__":
    add_canonical_tags()
    clean_sitemap()
    lowercase_post_aliases()
    apply_redirect_file()
    copy_old_cv_paths()
