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
