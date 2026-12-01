# Changelog

What changed in WebFluid-Web — the shared base in `fluid/`, the three apps and their deployment —
newest first. Changes to Ocean's marketplace and the other Additives are in each Additive's
`CHANGELOG.md`.

## Unreleased

- Agent docs: SKILL reorganised around task routes; eval cases in `.agents/evals/` for `claude plugin eval`.

- Cross-Additive integration scenarios live under `tests/integration/`. The host runs each suite in an isolated process using its package fixture.

- Ocean supplies its own default support email. Initial setup in browser and Flutter reads the username, role and optional email from the Users configuration. The shared support notice covers the maintainer, billing and merchant areas.

- **Guides for coding agents.** `.agents/SKILL.md` and `.agents/CONTRACT.md` describe the three apps, their
  routes and the configuration the host hands to its Additives, in the same shape as every Additive.
- **`httpx2` replaces `httpx`** for the sitemap index's request to Ocean. **Upgrade:** reinstall the
  requirements or rebuild the image.

## 1.0.0rc1 preparation — October and November 2026

- **Ocean's legal pages and the operator.** The terms are served by the `compliance` Additive from the
  host template `ocean/terms.html`, with canonical and language links; the operator, tax codes and contract
  variables are set in `fluid/config.py`. The licensing page lists the licence of every component.
- **Discovery restyled.** New cards, styling and sitemap dates for Ocean's start page.
- **Fonts served from the site.** Inter, Sora and JetBrains Mono ship in `fluid/static/fonts/`; no font is
  loaded from a third party.
- **Harder documentation routing.** Hidden files, paths outside a version and odd characters answer `404`.
- **Proxy trust.** `PROXY_FIX` is on; the trusted proxy addresses come from the local config.
  **Upgrade:** set `PROXY_TRUSTED_HOSTS` in `fluid/_my_config.py` to the proxy network.
- **Docker stack.** `docker-compose.yml` runs the three apps from one image behind Traefik.
- **Why it exists.** The README explains the idea of building from maintained Additives.

## 1.0.0b3 — August 17, 2026

- **Documentation for 1.0.0b3.**
- **Sitemaps and discovery.** The sitemap index takes Ocean's own timestamp; discovery and its
  translations were reworked.

## 1.0.0b1 and 1.0.0b2 — August 2026

- **Documentation for 1.0.0b1 and 1.0.0b2.**
- **Markdown for agents.** Every documentation page is also served as Markdown — with a `.md` suffix or
  `Accept: text/markdown` — plus `/llms.txt` and `/llms-full.txt`.
- **Crawler support.** `robots.txt` and the text routes answer `HEAD`; sitemaps send `Last-Modified` and
  answer `304`.
- **Theming** follows the framework's theme system.

## 1.0.0a2 — July 2026

- **Ocean deployment.** The project runs as three apps; Ocean gets its discovery page, terms and
  licensing.
- **Documentation for 1.0.0a2**, versioned next to 1.0.0a1.
- **SEO.** Canonical and language links, automated sitemaps, a fixed language selector and a mobile footer.

## 1.0.0a1 — May 2026

- **Landing page and documentation.** The first landing page and the documentation written as one
  story, from an empty project to the layout `wf create project` generates.
