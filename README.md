[简体中文](README.zh-CN.md) | English | [Live Demo](https://yangtzehina.github.io/game-analytics-master/)

# Game Analytics Master

Zero-server game telemetry analytics and dual-track anomaly detection skill combining **TapDB**, **TapTap Developer CLI (`taptap-cli`)**, **Git code-ref verification**, and **self-contained static HTML reports**.

## Key Features

- **Dual-Track Monitoring (`scripts/collect.py`)**:
  - `--mode daily`: Collects complete-day metrics ending yesterday (`--days N`, strict `--days 1` support), runs ordered cohort funnels (`--event-model funnel`), settled retention cross-checks (`TapDB` vs `TapTap`), build-version recency comparison, and deterministic threshold rules.
  - `--mode alert`: Adds intraday checkpoint floors and completed-hour (`hr < now.hour`) same-hour-of-day drop detection, process-locked atomic cooldown state (`P0/P1/P2`), severity-escalation penetration (`P1 -> P0`), degradation re-triggering, `FIRING -> HEALTHY` recovery notifications, and separated `last_observed` / `last_delivered` tracking (`--notify`, `--dry-run`).
- **Two Static Report Formats (`scripts/render_report.py`)**:
  - `--format offline`: Zero-network single-file HTML report with bundled **ECharts 6.1.0** (`assets/vendor/echarts.min.js`).
  - `--format artifact`: Lightweight responsive Tailwind + SVG report.
  - Supports `--redact` to strip player authors, external review links, and local repository paths before sharing.
- **Strict Methodology & Security**:
  - Distinguishes `FIRING / HEALTHY / UNKNOWN / INSUFFICIENT_SAMPLE / NOT_APPLICABLE` rule states, preserves genuine `0%` metrics, verifies code references + line bounds against the configured Git ref, and escapes HTML/JSON outputs with pre-write QA gates.

## Prerequisites

- Python 3.10+
- Companion CLI tools installed locally:
  - [`tapdb-data-analysis`](https://developer.taptap.cn/) (`~/.agents/skills/tapdb-data-analysis/scripts/tapdb_query.py`) with `TAPDB_MCP_KEY_CN` or `TAPDB_MCP_KEY_SG` configured
  - `taptap-cli` (optional, for TapTap mini-game dashboard metrics and player reviews)

## Quick Start

1. Set up credentials outside the repo (see `.env.example`):

```bash
mkdir -p ~/.config/game-analytics-master
cp .env.example ~/.config/game-analytics-master/env
# Edit ~/.config/game-analytics-master/env with your TAPDB_MCP_KEY_CN / TAPDB_MCP_KEY_SG
```

2. Create a per-game config (gitignored under `configs/*.json`):

```bash
cp configs/game.template.json configs/<game-slug>.json
```

3. Run daily collection or live alert check:

```bash
python3 scripts/collect.py --config configs/<game-slug>.json --mode daily
python3 scripts/collect.py --config configs/<game-slug>.json --mode alert --notify
```

4. Render reports:

```bash
python3 scripts/render_report.py \
  --snapshot ~/.local/share/game-analytics-master/<game-slug>/<game-slug>-YYYY-MM-DD-snapshot.json \
  --diagnosis ~/.local/share/game-analytics-master/<game-slug>/<game-slug>-YYYY-MM-DD-diagnosis.json \
  --format offline \
  --out ~/.local/share/game-analytics-master/<game-slug>/<game-slug>-YYYY-MM-DD.html
```

## Sanitized Example (`examples/gravity-racer/`)

- **Live Interactive Demo (GitHub Pages)**: https://yangtzehina.github.io/game-analytics-master/

[![Live Interactive Report Demo](docs/preview.png)](https://yangtzehina.github.io/game-analytics-master/)

Try rendering interactive reports immediately without API keys using the sanitized **Gravity Racer** demo bundle in [`examples/gravity-racer/`](examples/gravity-racer/README.md):

```bash
python3 scripts/render_report.py \
  --snapshot examples/gravity-racer/snapshot.example.json \
  --diagnosis examples/gravity-racer/diagnosis.example.json \
  --format offline \
  --out /tmp/gravity-racer-demo-offline.html
```

## Tests

```bash
python3 -m unittest discover -s tests -v
```
