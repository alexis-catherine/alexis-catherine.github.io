# Self-hosted fonts

Copies of the Google Fonts used by the site's Bootstrap themes, so pages don't
wait on fonts.googleapis.com:

- Source Sans Pro 300/400/700 (Cosmo, light mode)
- Lato 400/400 italic/700 (Darkly, dark mode)

Latin and latin-ext subsets in woff2, downloaded from Google Fonts in
December 2026. Both families are under the SIL Open Font License 1.1
(OFL-*.txt). The @font-face rules are in `../fonts.scss`; Quarto copies the
files into `site_libs/bootstrap/fonts/` when it renders.
