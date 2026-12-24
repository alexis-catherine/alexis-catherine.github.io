# alexis-catherine.github.io

My academic website, built with [Quarto](https://quarto.org). Every push to `master`
rebuilds and publishes the site through GitHub Actions. You can edit any file
directly on github.com and the site updates a minute or two later.

## Common updates

| To update… | Edit this file |
|---|---|
| Bio | `index.qmd` |
| Positions, education, grants, awards, talks, teaching, mentoring, service, datasets | `data/cv.yml` |
| Research vision and aims | `research.qmd` |
| Papers | `publications.yml` (copy an entry, edit the fields, set `section`) |
| CV styling (fonts, colors, spacing) | `_cv/cv-preamble.tex` |
| Navigation bar, social links | `_quarto.yml` |
| Library page (unlisted) and the movie, board game, video game and book pages under it | `library/` |

## The CV

The PDF CV at `files/Garretson_CV.pdf` is generated on every build from `data/cv.yml`
and `publications.yml` by `scripts/build_cv.py`, and typeset with LaTeX. The home page,
Teaching page and Data Packages page read from the same file, so one edit updates
everything. Pull requests also build a preview PDF, downloadable from the
"Preview CV on pull requests" run under the PR's Checks tab.

## Adding a news item

Create a folder in `news/`, for example `news/2027-new-grant/`, with an `index.qmd`:

```markdown
---
title: "Awarded a new grant"
date: 2027-01-15
categories: [Awards and Fellowships]
image: featured.jpg   # optional, put the image in the same folder
---

A sentence or two about it, with a [link](https://example.org).
```

It appears automatically on the News page and in "Recent news" on the home page.

## Previewing locally (optional)

Install Quarto and TinyTeX (`quarto install tinytex`) and run `pip install pyyaml`,
then run `quarto preview` in this folder.

## Broken-link check

On the 1st of every month, GitHub Actions builds the site and checks every link
("Monthly link check" on the Actions tab; the "Run workflow" button runs it now).
If anything is broken it opens one issue, "Broken links on the website", assigned to
me, saying which link failed, which page it is on, and which file to edit. The issue
updates itself each month and closes itself once everything works. Sites that block
automated checkers are listed in `.lycheeignore`.

## New-paper and free-version check

On the 1st of every month, "Monthly paper check" (Actions tab) looks for papers
linked to my ORCID iD that aren't in `publications.yml` yet, for preprints on the
list that have since been published, and for new free copies (open access, PubMed
Central, preprints) of listed papers. It opens a pull request for each kind of
change, assigned to me; nothing goes on the site until I merge. Draft entries need a
quick check (section, student co-author `*`). Papers it already proposed are listed
under `seen:` in `data/paper_watch.yml` so they don't come back. It never adds
citation counts.

## Visitor stats

The site counts visits with [GoatCounter](https://www.goatcounter.com), which uses no
cookies and collects no personal data, so no cookie banner is needed. The dashboard is at
https://alexisgarretson.goatcounter.com and shows pages viewed and where visitors came
from (Google, Google Scholar, other sites). To see who arrives from a talk, put a link
with `?ref=` on the slide, e.g. `alexisgarretson.com/?ref=ashg-2027`; it shows up as
the referrer. To turn stats off, delete the `include-after-body` line in `_quarto.yml`.
