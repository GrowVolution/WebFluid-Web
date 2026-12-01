---
name: app-webfluid-web
description: Work on WebFluid-Web, the WebFluid project behind webfluid.dev, docs.webfluid.dev and ocean.webfluid.dev, and the workbench where the shared Additives are developed together. Load it before changing the landing page, the versioned documentation, Ocean's public shell pages (discovery, licensing, terms template), the shared layout, styling or fonts, the app configurations, the sitemaps and robots files, or before deciding whether a change belongs to the host or to an Additive under additives/. Its task router sends Additive work to that Additive's own SKILL and host work to the few contract sections it needs.
---

# WebFluid-Web — agent guide

<!-- index -->
This file is short enough to read whole; the ranges are for coming back to one section. Every file
it points to opens with an index of the same shape — read those first 30 lines, then only the ranges
the task needs.

- `28-44` **Task router**
- `45-57` **Do not build what it already does**
- `58-82` **Rules**
- `83-99` **Recipes**
  - `85-91` Release a documentation version
  - `92-99` Add a host page to an app
- `100-108` **Verify**
- `109-125` **Contract map**
<!-- /index -->

One project, three apps: `home`, `docs` and `ocean`, selected with `wf run <app>`. `fluid/` holds
the shared base and the few host pages of each app; Ocean's marketplace and everything behind it
come from Additives. `additives/` is also where the shared Additives live as their own repositories
and are developed side by side.

## Task router

| Task                                                     | Rules   | Read                                                                                                                                               |
|----------------------------------------------------------|---------|----------------------------------------------------------------------------------------------------------------------------------------------------|
| Add or change a host page of `home`, `docs` or `ocean`   | 1, 2, 4 | *Add a host page to an app*; CONTRACT the app's section and *Public origin*                                                                        |
| Release a documentation version                          | 3       | *Release a documentation version*; CONTRACT *docs* → *Pages*, *Configuration*                                                                      |
| SEO, canonical links, caching, sitemaps, robots          | 1       | CONTRACT *Caching helpers (`fluid/app/http.py`)* and the app's route table                                                                         |
| A setting or an app config                               | 6       | CONTRACT *Keys it sets for its Additives*; WebFluid skill *Where a value goes*                                                                     |
| Styling, fonts, the shared layout                        | 7       | CONTRACT *At a glance* (shared templates, fonts)                                                                                                   |
| Anything accounts, packages, payments, terms, peering do | 4, 5    | *Do not build what it already does*, then `additives/<id>/.agents/SKILL.md` — not their source                                                     |
| Fix or extend a shared Additive                          | 5       | That Additive's SKILL and CONTRACT; consumers mirror the same files afterwards                                                                     |
| A host table                                             | 9       | WebFluid skill rule 21                                                                                                                             |
| Framework behaviour (hooks, batteries, `wf` CLI)         | —       | WebFluid's own `.agents/SKILL.md` (`python -c "import webfluid, pathlib; print(pathlib.Path(webfluid.__file__).parent / '.agents' / 'SKILL.md')"`) |
| Test or verify                                           | —       | *Verify*                                                                                                                                           |

CONTRACT is [CONTRACT.md](CONTRACT.md); the *Contract map* below gives its ranges.

## Do not build what it already does

| Need                                                            | Already there                                             |
|-----------------------------------------------------------------|-----------------------------------------------------------|
| Package hub, purchases, licences, downloads, publisher profiles | `ocean` — `additives/ocean/.agents/SKILL.md`              |
| `/terms`, its captured revisions and change notices             | `compliance` with the host template `ocean/terms.html`    |
| Accounts, sign-in, two-factor, admin, tokens, chat              | `auth`, `users`, `users-admin`, `users-jwt`, `users-chat` |
| Payments, merchant onboarding, payouts                          | `stripe`, `stripe-connect`                                |
| Integrity of served scripts, peer checks                        | `peering`, `webfluid.utils.integrity`                     |
| Ocean's sitemap and its timestamp                               | `ocean` (`/hub/sitemap`, `/hub/sitemap/timestamp`)        |
| Canonical and language links                                    | `seo_context()` in `fluid/app/http.py`                    |
| Cache headers and `304`                                         | `cached()` / `cacheable()` in `fluid/app/http.py`         |

## Rules

1. **Know which app you are in.** `prepare_fluid()` branches on `fluid.name`; a route, a context
   processor or a translation added for one app does not exist in the others. `docs` runs without a
   database and without Additives — never make it depend on either.
2. **Routes are English.** Paths and route names are English, whatever language a page is written in;
   the language comes from the locale (`?lang=`).
3. **Documentation versions are append-only.** A new release copies the previous
   `fluid/templates/docs/<version>/` directory and is edited in place; a released version is never
   changed, it keeps the API of its release. Register it in `VERSIONS` and move `LATEST_VERSION`;
   the sitemap follows the file tree. Every chapter has an `.html` and an `.md` twin, and new pages
   go into `DOCS_ORDER`.
4. **Ocean's shell renders here, its behaviour lives in `ocean`.** `discovery`, `licensing` and the
   terms template only lay out what the Additives provide; logic, queries and translations stay in
   the Additive.
5. **Additives look only down.** Their code and Markdown name only what they require, never this
   site or Ocean; a consumer need becomes a generic extension of the lower contract. Fix a shared
   Additive here first; consumers such as `../vecta` mirror the same files.
6. **Non-secret config goes into `fluid/config.py`,** secrets and switches into `app_configs/<app>.ini`,
   a maintainer's local values into `fluid/_my_config.py`.
7. **Styling** goes into `fluid/static/css/tailwind_raw.css`; the compiled `tailwind.css` is
   generated. Fonts are served locally from `fluid/static/fonts/`.
8. **No code comments, no docstrings.**
9. **Model registration.** For new host tables, import all models in `fluid/models/__init__.py` and apply the same bind setup under `if not EXECUTION` and in `prepare_fluid()`. Shared Additives do this in their own model package and `before_enable`.

## Recipes

### Release a documentation version

1. Copy `fluid/templates/docs/<latest>/` to `fluid/templates/docs/<new>/`.
2. Edit the copy: overview, changed chapters (both `.html` and `.md`), `_nav.html`, `_nav.md`, `_llms.md`.
3. Add `<new>` to `VERSIONS` with `stage` and `date` (`%B %d, %Y`) and set `LATEST_VERSION`.
4. `wf run docs -d` and open `/latest/`, `/v/<previous>/`, `/llms.txt` and `/sitemap`.

### Add a host page to an app

1. Write the handler in the app's module under `fluid/app/` (`index.py`, `docs.py`, `ocean.py`) and pass
   `seo_context(ctx, <origin>)` to the template.
2. Register it in that app's `setup_*()` in `fluid/app/__init__.py`.
3. For Ocean, add the path to `OCEAN_SITEMAP_EXTRA`; for home, bump `HOME_LASTMOD`.
4. Document the route in `.agents/CONTRACT.md` and run `wf agents index`.

## Verify

- Run `python -m pytest -q tests/integration` from the host root for the cross-Additive scenarios. Each suite starts its own disposable project.
- `wf run <app> -d` and read the newest `logs/<app>/<timestamp>.log`; on `ocean` every Additive must
  report *Additive successfully registered*.
- `docs` needs neither database nor Redis; `ocean` needs both and the Alembic history in `migrate/`.
- After editing `.agents/` here or in an Additive: `wf agents index`, then `wf agents index --check`.
- An Additive's own tests: `python -m pytest -q -p no:cacheprovider` in its `tests/`.

## Contract map

<!-- index CONTRACT.md -->
Sections of `CONTRACT.md`, as that file stands now:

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
