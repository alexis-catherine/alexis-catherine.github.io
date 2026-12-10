# alexis-catherine.github.io

My academic website, built with [Quarto](https://quarto.org). Every push to `master`
rebuilds and publishes the site through GitHub Actions. You can edit any file
directly on github.com and the site updates a minute or two later.

## Common updates

| To update… | Edit this file |
|---|---|
| Bio, positions, education, funding | `index.qmd` |
| Research vision and aims | `research.qmd` |
| Papers | `publications.yml` (copy an entry, edit the fields, set `section`) |
| Teaching and mentoring | `teaching.qmd` |
| CV | replace `files/Garretson_CV.pdf` |
| Navigation bar, social links | `_quarto.yml` |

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

Install Quarto, then run `quarto preview` in this folder.
