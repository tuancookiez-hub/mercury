# Hermes Tier Architecture

Hermes ships in three editions. One base codebase, three feature surfaces, selected at startup by the `HERMES_TIER` environment variable.

## Tiers

| Tier            | Audience              | Price  | Highlights                                                                                       |
|-----------------|-----------------------|--------|--------------------------------------------------------------------------------------------------|
| **Community**   | Consumers / hobbyists | Free   | Buyer chat · base Merchant chat · product discovery · Stripe test-mode purchases                 |
| **Pro**         | SMBs, power merchants | Paid   | Everything in Community **plus**: audit log · role pill · saved filter views · CSV export · chat history |
| **Enterprise**  | Mid-market / B2B      | Custom | Everything in Pro **plus**: B2B companies · Net 30 terms · refund flow · trust layer (signed offers) · audit chain |

The demo default is `enterprise` so reviewers see the full surface area. Set `HERMES_TIER=community` or `HERMES_TIER=pro` to narrow it down.

## Feature matrix (detailed)

| Feature                         | Community | Pro | Enterprise |
|---------------------------------|:---------:|:---:|:----------:|
| Buyer chat (Hermes Shopper)     |    ✅     | ✅  |     ✅     |
| Base merchant chat              |    ✅     | ✅  |     ✅     |
| Product feed / cross-merchant compare | ✅ | ✅  |     ✅     |
| Stripe test-mode purchases      |    ✅     | ✅  |     ✅     |
| Audit log                       |           | ✅  |     ✅     |
| Role pill (Owner/Admin/Staff/Auditor) |     | ✅  |     ✅     |
| Saved filter views              |           | ✅  |     ✅     |
| CSV export of orders            |           | ✅  |     ✅     |
| Chat history / session replay   |           | ✅  |     ✅     |
| B2B companies (multi-org buyers) |          |     |     ✅     |
| Net 30 terms                    |           |     |     ✅     |
| Refund flow                     |           |     |     ✅     |
| Trust layer (signed offers)     |           |     |     ✅     |
| Tamper-evident audit chain      |           |     |     ✅     |

## Selecting a tier

Three ways, lowest precedence first:

1. **Env var** (recommended for local dev):
   ```bash
   HERMES_TIER=community python src/hermes-skills/merchant/scripts/combined_merchant_dashboard.py
   HERMES_TIER=pro       python src/hermes-skills/merchant/scripts/combined_merchant_dashboard.py
   HERMES_TIER=enterprise python src/hermes-skills/merchant/scripts/combined_merchant_dashboard.py
   ```
2. **docker-compose** — each service sets its own tier via the `environment:` block (see `docker-compose.yml`). The `buyer` service runs `community`, the `merchant` and `acp-server` services run `enterprise`.
3. **Default** — if `HERMES_TIER` is unset, the dashboard defaults to `enterprise` (so the demo never looks broken).

Invalid values are normalised to `enterprise` rather than raising — a typo in the env var should not crash the server.

## Where the tier lives in code

- `src/hermes-skills/merchant/scripts/combined_merchant_dashboard.py`
  - `get_active_tier()` — reads `HERMES_TIER` from the env, defaults to `enterprise`.
  - `do_GET` / `do_POST` — every gated handler calls a small helper that returns `403 {"error": "tier_required", ...}` when the active tier is too low.
  - `GET /api/tier` — returns `{tier, features: [...]}` so the UI can render the sidebar badge.
  - `DASHBOARD_HTML` — `<div class="sb-tier">` in the sidebar is hydrated by `GET /api/tier` at page load.

- `config/merchants.json` — the merchant registry. The dashboard loads it at startup; if the file is missing or unparseable it falls back to a hardcoded list so the demo never breaks.

## Config-file format choice: JSON (not YAML)

The plan originally called for `merchants.yaml`. We chose **JSON** for two reasons:

1. **Stdlib-only.** `json` is in the Python standard library. `yaml` is not — it needs PyYAML, which violates the "no pip installs for the demo" rule. The `pyproject.toml` does declare a `yaml` extras-set as a courtesy for users who do install PyYAML, but the runtime code never depends on it.
2. **Round-trips cleanly.** JSON's `json.dumps`/`json.loads` is loss-less and trivial; YAML's quirks (anchors, implicit strings, indentation sensitivity) add risk for a 6-line config file.

If your tooling pipeline already produces YAML and you'd rather keep that, install with `pip install -e .[yaml]` and add a small `yaml.safe_load` branch in `load_merchants_config()` — the file extension swap is the only change required.

## Docker / compose

`docker-compose.yml` at the repo root defines three services that mirror the tier model:

| Service       | Image                | HERMES_TIER | Port |
|---------------|----------------------|-------------|------|
| `buyer`       | `./sandboxes/community`   | `community`  | 8095 |
| `merchant`    | `./sandboxes/enterprise`  | `enterprise` | 8096 |
| `acp-server`  | `./sandboxes/enterprise`  | `enterprise` | 8081 |

The Dockerfiles under `sandboxes/community/Dockerfile` and `sandboxes/enterprise/Dockerfile` are **architectural templates**. They will not build cleanly until the rest of the repo is wired into the container image (a `COPY . .` against a Windows checkout is also fraught). They're here to make the tier/sandbox boundary explicit and to give a future container-image PR a concrete starting point.

## Adding a new tier

If you ever need a fourth tier (e.g. `team` between `pro` and `enterprise`):

1. Add it to the `TIER_FEATURES` map in `combined_merchant_dashboard.py`.
2. Update the matrix above.
3. Add a service to `docker-compose.yml` if it gets its own runtime surface.
4. Update the `validate_tier()` normalisation list (anything not in the set collapses to `enterprise`).
