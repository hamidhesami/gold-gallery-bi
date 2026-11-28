# Gold Gallery BI

Gold Gallery BI collects public product snapshots from Iranian gold and jewelry websites, normalizes uneven catalogs, and builds a local comparison dashboard with category-by-weight heatmaps.

The project currently supports Kia, Doris, Parasteh, Taj, Saatchi, Mio Gold, Eli Gallery, Avanegare, Ora Gallery, and Hematite. Each site keeps an independent SQLite history. The dashboard compares only fields that were actually observed and makes missing coverage visible.

> The primary project documentation is Persian. Start with [README فارسی](README_FA.md). AI coding agents must also read [AGENTS.md](AGENTS.md) before changing code or data contracts.

## Quick start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
playwright install chromium

# inspect the current databases
python3 scripts/gallery_crawl_status.py --all-runs

# rebuild and serve the local dashboard
python3 dashboard/build_gallery_bi_report.py
python3 dashboard/gallery_bi_server.py --port 8765
```

Open <http://127.0.0.1:8765/>. The server binds to loopback only and is not a public deployment.

## Documentation map

| Document | Purpose |
|---|---|
| [Persian README](README_FA.md) | Project overview and common commands |
| [Agent guide](AGENTS.md) | Required workflow and invariants for AI agents |
| [AI context](docs/AI_CONTEXT_FA.md) | Compact project briefing for a new AI session |
| [Architecture](docs/ARCHITECTURE_FA.md) | Components and data flow |
| [Data model](docs/DATA_MODEL_FA.md) | SQLite entities, keys, provenance, and null semantics |
| [Analytics contracts](docs/ANALYTICS_CONTRACTS_FA.md) | Categories, weights, inventory, pricing, and sales rules |
| [Operations](docs/OPERATIONS_FA.md) | Crawl, audit, report, and dashboard runbook |
| [Limitations](docs/LIMITATIONS_FA.md) | Known source and interpretation limits |

## Core principles

- Preserve immutable crawl snapshots; never overwrite history to make a report look complete.
- `NULL`, zero, and not published are different states.
- Keep raw site categories and map them to a versioned common taxonomy.
- Use the same category rows and weight bands for every gallery heatmap.
- Treat `in_stock`, `made_to_order`, `out_of_stock`, and `unknown` separately.
- Do not call reviews, views, rankings, favorites, or stock changes “sales.”
- Compute effective premium only from aligned final price, gold weight, and site gold rate for the same product or variant observation.
- Follow `robots.txt`, public access limits, and conservative request rates.

## Main entry points

- Shared crawler: `python3 -m gold_gallery_crawler.core SITE`
- Per-site wrappers: `crawlers/crawl_<site>.py`
- Hematite crawler: `crawlers/hematite_crawler.py`
- Report builder: `dashboard/build_gallery_bi_report.py`
- Local server: `dashboard/gallery_bi_server.py`
- Reference databases: `gallery_databases/*.sqlite3`
- Generated report: `outputs/gallery_bi_v2/gallery_comparison_report.html`

The current report builder contains an explicit snapshot selection. Read [Operations](docs/OPERATIONS_FA.md) before switching the analytical baseline to newer crawl runs.
