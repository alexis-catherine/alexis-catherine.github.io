#!/usr/bin/env python3
"""Post-render search-engine fixes for the Quarto site.

Runs after `quarto render` (see post-render in _quarto.yml) and edits _site/:

1. Adds <link rel="canonical"> to every page, using clean URLs
   (https://.../ instead of .../index.html), and copies description-meta
   into the link-preview description.
2. Rewrites sitemap.xml to use the same clean URLs, and leaves out pages
   that ask search engines to skip them (noindex).
3. Writes redirect pages for old URLs listed in data/redirects.yml, and
   lower-case copies of the /post/<Name>/ aliases (Hugo served lower case).
4. Copies the CV to old PDF paths that are still linked from elsewhere, and
   copies the papers, slides and handouts the Hugo site kept in its page
   folders back to their old paths (data/legacy_files.yml).
5. Accessibility fixes for Quarto listings: the category thumbnails get
   empty alt text (they are decorative; the post title names the link), the
   duplicate thumbnail links on the News page are hidden from screen readers
   and the tab order, and listing titles get an aria-level so heading levels
   don't skip (grid cards are <h5> under an h2; News page titles are <h3>
   under the h1). Nothing changes visually.
6. Gives pages without a description-meta (news posts) a meta description
   taken from their first paragraph, so search results show a real snippet.
7. Removes role="menu" from the mobile navbar toggle button (Quarto sets it,
   but a button that opens a collapse is not a menu).
8. Speed on phones: preloads the main text font (served from this site, see
   fonts.scss), lets the Quarto scripts download without holding up the
   first paint (defer), and keeps the dark-mode stylesheet from blocking the
   page for visitors in light mode. Nothing changes visually.
9. Adds the full favicon set (48px+ PNGs, which Google Search needs, an
   Apple touch icon and a web manifest) next to Quarto's favicon.ico link.
10. Home page: splits the link buttons under the photo into research
    profiles and a separate "Contact" group (Email, LinkedIn, Bluesky).
    Quarto's about template only has one list of links, so the split
    happens here; which links count as contact is set in CONTACT_LINKS.
"""

import html as htmllib
import os
import re
import shutil
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / os.environ.get("QUARTO_PROJECT_OUTPUT_DIR", "_site")
BASE = "https://alexisgarretson.com/"
# Quarto copies the self-hosted fonts named in fonts.scss here.
FONT_PRELOAD = (
    '<link rel="preload" href="/site_libs/bootstrap/fonts/source-sans-pro-400.woff2"'
    ' as="font" type="font/woff2" crossorigin>\n'
)
ICON_LINKS = (
    '<link rel="icon" type="image/png" sizes="48x48" href="/images/icons/favicon-48.png">\n'
    '<link rel="icon" type="image/png" sizes="96x96" href="/images/icons/favicon-96.png">\n'
    '<link rel="icon" type="image/png" sizes="192x192" href="/images/icons/favicon-192.png">\n'
    '<link rel="apple-touch-icon" sizes="180x180" href="/images/icons/apple-touch-icon.png">\n'
    '<link rel="manifest" href="/site.webmanifest">\n'
)
# Home-page links (about.links in index.qmd) that go under "Contact".
CONTACT_LINKS = ("mailto:", "linkedin.com/", "bsky.app/")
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


def add_missing_description(html: str) -> str:
    """Fill <meta name="description"> from the first paragraph of the page."""
    if 'name="description"' in html:
        return html
    main = html.find('id="quarto-document-content"')
    if main < 0:
        return html
    start = html.find("</header>", main)
    start = main if start < 0 else start
    m = re.search(r"<p>(.*?)</p>", html[start:], flags=re.S)
    if not m:
        return html
    text = htmllib.unescape(re.sub(r"<[^>]+>", "", m.group(1)))
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) < 40:
        return html
    if len(text) > 160:
        text = text[:157].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
    tag = f'<meta name="description" content="{htmllib.escape(text, quote=True)}">\n'
    return html.replace("</head>", tag + "</head>", 1)


def fix_listing_accessibility(html: str) -> str:
    html = re.sub(
        r'<img(?![^>]*\balt=)([^>]*class="thumbnail-image[^"]*"[^>]*)>',
        r'<img alt=""\1>',
        html,
    )
    html = html.replace(
        '<div class="thumbnail"><a href=',
        '<div class="thumbnail"><a aria-hidden="true" tabindex="-1" href=',
    )
    html = html.replace(
        '<h5 class="no-anchor card-title listing-title">',
        '<h5 class="no-anchor card-title listing-title" aria-level="3">',
    )
    if "<h2" not in html:
        html = html.replace(
            '<h3 class="no-anchor listing-title">',
            '<h3 class="no-anchor listing-title" aria-level="2">',
        )
    return html


# Runs right after the dark-mode <link>s. They start with media="not all", so
# they download in the background instead of blocking the first paint. Quarto's
# colour-scheme script (start of <body>) switches sheets on and off through
# their rel attribute; this puts media back as soon as a dark sheet is switched
# on, straight away for visitors who chose dark mode, otherwise when they
# press the toggle.
DARK_CSS_SCRIPT = """<script>/* dark-css-nonblocking */
(function () {
  var dark = false;
  try { dark = window.localStorage.getItem("quarto-color-scheme") === "alternate"; } catch (e) {}
  document.querySelectorAll("link.quarto-color-alternate[media='not all']").forEach(function (l) {
    if (dark) { l.removeAttribute("media"); return; }
    new MutationObserver(function (changes, obs) {
      if (l.rel === "stylesheet") { l.removeAttribute("media"); obs.disconnect(); }
    }).observe(l, { attributes: true, attributeFilter: ["rel"] });
  });
})();
</script>
"""


def speed_up_loading(html: str) -> str:
    if "source-sans-pro-400.woff2" not in html:
        html = re.sub(
            r'(<meta charset="utf-8">\n)', lambda m: m.group(1) + FONT_PRELOAD,
            html, count=1,
        )
    # Quarto puts its scripts in <head> without defer, so the page waits for
    # all of them before showing anything. Its inline code only uses them
    # once the page has loaded (DOMContentLoaded), which deferred scripts run
    # before, in the same order, so defer is safe.
    html = re.sub(
        r'<script src="((?:\.\./)*|\./)?site_libs/([^"]+)"></script>',
        lambda m: f'<script defer src="{m.group(1) or ""}site_libs/{m.group(2)}"></script>',
        html,
    )
    if "dark-css-nonblocking" not in html and 'quarto-color-alternate"' in html:
        html = re.sub(
            r'(<link href="[^"]+" rel="stylesheet")( [^>]*class="[^"]*quarto-color-alternate"[^>]*>)',
            r'\1 media="not all"\2',
            html,
        )
        last = [m.end() for m in re.finditer(r'<link [^>]*quarto-color-alternate[^>]*>\n?', html)][-1]
        html = html[:last] + DARK_CSS_SCRIPT + html[last:]
    return html


def split_home_links() -> None:
    page = SITE / "index.html"
    if not page.exists():
        return
    html = page.read_text(encoding="utf-8")
    m = re.search(r'<div class="about-links">(.*?)</div>', html, re.S)
    if not m or "about-contact" in html:
        return
    links = re.findall(r'\s*<a [^>]*class="about-link".*?</a>', m.group(1), re.S)
    contact = [a for a in links if any(k in a for k in CONTACT_LINKS)]
    profiles = [a for a in links if a not in contact]
    if not contact or not profiles:
        return
    new = (
        '<div class="about-links">' + "".join(profiles) + "\n</div>\n"
        '<section class="about-contact" aria-labelledby="about-contact-heading">\n'
        '<h2 id="about-contact-heading" class="about-contact-heading">Contact</h2>\n'
        '<div class="about-links">' + "".join(contact) + "\n</div>\n</section>"
    )
    page.write_text(html[: m.start()] + new + html[m.end():], encoding="utf-8")


def add_canonical_tags() -> None:
    for path in SITE.rglob("*.html"):
        rel = str(path.relative_to(SITE))
        if rel.startswith("site_libs"):
            continue
        html = path.read_text(encoding="utf-8")
        if is_redirect_page(html) or "</head>" not in html:
            continue  # skips redirects and verification files like google*.html
        if rel != "404.html":
            html = add_missing_description(html)
        html = match_share_description(html)
        html = fix_listing_accessibility(html)
        html = re.sub(
            r'(<button class="navbar-toggler"[^>]*?) role="menu"', r"\1", html
        )
        if "/images/icons/favicon-48.png" not in html:
            html = re.sub(
                r'(<link href="[^"]*favicon\.ico" rel="icon">\n?)',
                lambda m: m.group(1).rstrip("\n") + "\n" + ICON_LINKS,
                html,
                count=1,
            )
        html = speed_up_loading(html)
        if rel == "404.html":
            tag = '<meta name="robots" content="noindex">\n'
        elif 'rel="canonical"' in html:
            tag = ""
        else:
            tag = f'<link rel="canonical" href="{clean_url(rel)}">\n'
        html = html.replace("</head>", tag + "</head>", 1)
        path.write_text(html, encoding="utf-8")


def asks_noindex(url: str) -> bool:
    page = SITE / url.removeprefix(BASE)
    if page.is_dir():
        page = page / "index.html"
    return page.is_file() and bool(
        re.search(r'<meta name="robots" content="noindex', page.read_text(encoding="utf-8"))
    )


def clean_sitemap() -> None:
    sitemap = SITE / "sitemap.xml"
    if not sitemap.exists():
        return
    xml = sitemap.read_text(encoding="utf-8")
    xml = re.sub(r"<loc>([^<]*?)index\.html</loc>", r"<loc>\1</loc>", xml)
    xml = re.sub(
        r"\s*<url>\s*<loc>([^<]*)</loc>.*?</url>",
        lambda m: "" if asks_noindex(m.group(1)) else m.group(0),
        xml,
        flags=re.S,
    )
    # The CV is published as a PDF; drop any HTML build of it.
    xml = re.sub(
        r"\s*<url>\s*<loc>[^<]*files/Garretson_CV\.html</loc>.*?</url>", "", xml,
        flags=re.S,
    )
    # Unlisted pages (shared by direct link only).
    xml = re.sub(
        r"\s*<url>\s*<loc>[^<]*speaker-kit\.html</loc>.*?</url>", "", xml,
        flags=re.S,
    )
    sitemap.write_text(xml, encoding="utf-8")


def write_redirect(old_path: str, target: str) -> None:
    page = SITE / old_path.strip("/")
    if page.suffix != ".html":
        page = page / "index.html"
    if page.exists() and not is_redirect_page(page.read_text(encoding="utf-8")):
        return  # never overwrite a real page
    url = target if target.startswith("http") else BASE + target.lstrip("/")
    page.parent.mkdir(parents=True, exist_ok=True)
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


def copy_legacy_files() -> None:
    data = yaml.safe_load((ROOT / "data" / "legacy_files.yml").read_text()) or {}
    for old, src in data.items():
        source = ROOT / src
        if not source.is_file():
            raise SystemExit(f"data/legacy_files.yml: {src} not found")
        dest = SITE / old.strip("/")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)


if __name__ == "__main__":
    split_home_links()
    add_canonical_tags()
    clean_sitemap()
    lowercase_post_aliases()
    apply_redirect_file()
    copy_old_cv_paths()
    copy_legacy_files()
