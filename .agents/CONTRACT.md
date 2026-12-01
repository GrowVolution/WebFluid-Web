# WebFluid-Web — Contract

<!-- index -->
Read this file in parts. Each range is `first-last` as the file stands now — open one with the Read
tool's `offset`/`limit`, or `sed -n 'first,lastp'`.

- `25-38` **At a glance**
- `39-61` **Shared behaviour**
  - `41-53` Public origin
  - `54-61` Caching helpers (`fluid/app/http.py`)
- `62-73` **home**
- `74-104` **docs**
  - `86-96` Pages
  - `97-104` Configuration
- `105-132` **ocean**
  - `117-132` Keys it sets for its Additives
- `133-135` **Events / Queries**
<!-- /index -->

The surface the host package `fluid/` adds for each of the three apps that run from this project:
`home` (webfluid.dev), `docs` (docs.webfluid.dev) and `ocean` (ocean.webfluid.dev). Everything
behind Ocean's public shell — accounts, packages, purchases, licences, the hub — belongs to the
Additives and is documented in each Additive's `.agents/CONTRACT.md`.

## At a glance

| What             | Where                                                                                                                              |
|------------------|------------------------------------------------------------------------------------------------------------------------------------|
| Apps             | `home`, `docs`, `ocean` — one `app_configs/<app>.ini` each, selected with `wf run <app>`                                           |
| Factory          | `fluid/__init__.py` → `prepare_fluid()` branches on `fluid.name`                                                                   |
| Routers          | `home_router`, `docs_router`, `ocean_router` in `fluid/app/__init__.py`, filled by `setup_home()`, `setup_docs()`, `setup_ocean()` |
| Shared templates | `base.html`, `partials/_nav.html`, `partials/_footer.html`, `sitemaps/`                                                            |
| Fonts            | Served from `fluid/static/fonts/`, linked through `add_source` on every app                                                        |
| Locales          | `en`, `de` (`BABEL_SUPPORTED_LOCALES`); host translations in `fluid/i18n/default.json` (`home` only)                               |
| Jinja globals    | `home`, `docs`, `ocean` (the running app's public origin), `latest`; `versions` on `docs`                                          |
| Database         | none of its own; `ocean` uses the Additives' tables, `docs` runs without a database                                                |
| Additives        | only on `ocean`: the `[additives]` section of `app_configs/ocean.ini`                                                              |

## Shared behaviour

### Public origin

Each app picks its public origin from a config key and falls back to the production host:

| App     | Key         | Fallback                     |
|---------|-------------|------------------------------|
| `home`  | `HOME_URL`  | `https://webfluid.dev`       |
| `docs`  | `DOCS_URL`  | `https://docs.webfluid.dev`  |
| `ocean` | `OCEAN_URL` | `https://ocean.webfluid.dev` |

The origin is exposed as the Jinja globals `home`, `docs` and `ocean` (all three carry the running
app's origin) and replaces `BASE_URL` when `BASE_URL` is still the framework default.

### Caching helpers (`fluid/app/http.py`)

| Helper                                         | Answer                                                                                          |
|------------------------------------------------|-------------------------------------------------------------------------------------------------|
| `cached(content, media_type)`                  | `Cache-Control: public, max-age=3600`                                                           |
| `cacheable(ctx, content, media_type, lastmod)` | Same plus `Last-Modified` from an ISO date; `304` when `If-Modified-Since` is not older         |
| `seo_context(ctx, base, path=None)`            | `canonical` (with `?lang=` when a supported one is given), `alternates` per locale, `x_default` |

## home

| Route                   | Name              | Answer                                                  |
|-------------------------|-------------------|---------------------------------------------------------|
| `GET /`                 | `handle_request`  | `index.html` with `seo_context`                         |
| `GET, HEAD /robots.txt` | `handle_robots`   | `text/plain`; points to `/sitemaps` and `/sitemap`      |
| `GET /sitemap`          | `handle_sitemap`  | `application/xml`; the landing page with `HOME_LASTMOD` |
| `GET /sitemaps`         | `handle_sitemaps` | `application/xml` sitemap index of home, docs and ocean |

`/sitemaps` takes the docs date from `VERSIONS[LATEST_VERSION]["date"]` and asks
`<OCEAN_URL>/hub/sitemap/timestamp` (5 s timeout) for Ocean's; without an answer it uses today.

## docs

| Route                      | Name               | Answer                                                                     |
|----------------------------|--------------------|----------------------------------------------------------------------------|
| `GET /`                    | —                  | `301` to `/latest/`                                                        |
| `GET /latest/{path}`       | `handle_latest`    | The page of `LATEST_VERSION`                                               |
| `GET /v/{version}/{path}`  | `handle_request`   | The page of `version`; `302` to `/latest/{path}` for the latest one        |
| `GET, HEAD /robots.txt`    | `handle_robots`    | `text/plain`; points to `/sitemap` and the Markdown mirror                 |
| `GET /sitemap`             | `handle_sitemap`   | `application/xml`; every HTML page of every version                        |
| `GET, HEAD /llms.txt`      | `handle_llms`      | `text/markdown`; `docs/<latest>/_llms.md`                                  |
| `GET, HEAD /llms-full.txt` | `handle_llms_full` | `text/markdown`; every Markdown page of the latest version in `DOCS_ORDER` |

### Pages

- A path maps to `fluid/templates/docs/<version>/<path>.html`; an empty path is `index`.
- The Markdown twin `<path>.md` is served for an explicit `.md` suffix or for
  `Accept: text/markdown`, with `Vary: Accept` and a `Link: <…>; rel="canonical"` header.
- Paths with `\`, `:`, a part starting with `_` or `.`, or leaving the version directory answer `404`
  (`errors/404.html`).
- Every page renders with `version`, `stage`, `date`, `base` (`/latest/` or `/v/<version>/`),
  `canonical`, `html_url`, `markdown_url` and the rendered `docs/<version>/_nav.html` (or `_nav.md`).
  An older page whose name exists in the latest version links canonically to the latest one.

### Configuration

| Key              | Meaning                                                                |
|------------------|------------------------------------------------------------------------|
| `VERSIONS`       | `{version: {"stage", "date"}}`; `date` is written as `%B %d, %Y`       |
| `LATEST_VERSION` | The version served under `/latest/`                                    |
| `DOCS_ORDER`     | Page order of `/llms-full.txt`; pages not listed follow alphabetically |

## ocean

| Route                   | Name               | Answer                                                                                  |
|-------------------------|--------------------|-----------------------------------------------------------------------------------------|
| `GET /`                 | `handle_discovery` | `ocean/discovery/index.html` with `user`, `q` and `seo_context`                         |
| `GET, HEAD /robots.txt` | `handle_robots`    | `text/plain`; disallows `/hub/$`, `/hub/api/`, `/hub/invite/`; points to `/hub/sitemap` |
| `GET /licensing`        | `handle_licensing` | `ocean/licensing.html` with `user` and `seo_context`                                    |
| `/terms`                | —                  | Served by `compliance` with the host template `ocean/terms.html`                        |

`terms_context()` is a context processor that adds `seo_context` for the `COMPLIANCE_TERMS_URL`
page only, so the terms page gets its canonical and language links.

### Keys it sets for its Additives

| Key                                | Value                                                                        | Read by         |
|------------------------------------|------------------------------------------------------------------------------|-----------------|
| `COMPLIANCE_TERMS_TEMPLATE`        | `ocean/terms.html`                                                           | `compliance`    |
| `COMPLIANCE_OPERATOR`              | GrowVolution e.V., brand *WebFluid Ocean*                                    | `compliance`    |
| `COMPLIANCE_VARIABLES`             | `partner: seller`, `threshold: 3`, `days: 30`                                | `compliance`    |
| `STRIPE_TAX_CODES`                 | `ocean.package.b2c` → `txcd_10202000`, `ocean.package.b2b` → `txcd_10202003` | `stripe`        |
| `OCEAN_INDEX_LASTMOD`              | Date of the discovery page in Ocean's sitemap                                | `ocean`         |
| `OCEAN_SITEMAP_EXTRA`              | `/terms`, `/licensing` with their dates                                      | `ocean`         |
| `USERS_ADMIN_EMAIL`                | Ocean supplies its operator address unless overridden in `_my_config.py`     | `users`         |
| `USERS_MOBILE_SIGNATURES`          | `("dev.webfluid.ocean",)` unless `_my_config.py` sets one                    | `users`, `auth` |
| `PROXY_FIX`, `PROXY_TRUSTED_HOSTS` | `True`; trusted hosts from `_my_config.py`, else loopback                    | framework       |

`APP_CONFIG` turns FastAPI's `/docs` and `/redoc` off for every app.

## Events / Queries

The host registers and consumes no events or queries; `/sitemaps` reads Ocean over HTTP.
