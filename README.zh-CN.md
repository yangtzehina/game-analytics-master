简体中文 | [English](README.md) | [🌐 在线网页演示 (Live Demo)](https://yangtzehina.github.io/game-analytics-master/)

# Game Analytics Master（游戏数据分析大师）

零服务端游戏数据分析与双轨异动巡检 Skill：结合 **TapDB**、**TapTap 开发者 CLI（`taptap-cli`）**、**Git 代码引用核验** 与 **单文件静态 HTML 交互式报告**，在分析时刻固化静态快照并给出可执行调优建议。

## 核心能力

- **双轨采集与规则巡检（`scripts/collect.py`）**：
  - `--mode daily`：按配置时区拉取**截至昨日完整日**的数据（支持 `--days N`，严格支持 `--days 1`），计算有序人群漏斗（`--event-model funnel`）、已结算双源次日留存交叉核对（`TapDB` vs `TapTap`）、按构建时间推断新老版本的回归对比，以及确定性规则红线。
  - `--mode alert`：叠加今日实时时点下限与**完整小时**同比/环比活跃暴跌检测（`hr < now.hour`），内置文件锁与原子状态持久化、分级冷却（`P0/P1/P2`）、严重度升级无条件穿透（`P1 → P0`）、恶化重报、严格恢复通知（仅 `FIRING → HEALTHY` 触发），并隔离观察状态 `last_observed` 与推送状态 `last_delivered`（支持 `--notify`、`--dry-run`）。
- **双形态静态交互网页报告（`scripts/render_report.py`）**：
  - `--format offline`：内嵌 **ECharts 6.1.0**（`assets/vendor/echarts.min.js`）的完全离线单文件 HTML，双击或离线转发即可交互查看。
  - `--format artifact`：基于 Tailwind + SVG 的轻量交互式网页报告。
  - `--redact`：面向公开/外部共享的脱敏导出模式（清空游戏名/slug、项目与开发者 ID、玩家评论内容与链接、告警敏感摘要、`code_context` 及自由文本诊断）。
- **方法论与安全门禁**：
  - 区分 `FIRING / HEALTHY / UNKNOWN / INSUFFICIENT_SAMPLE / NOT_APPLICABLE` 规则状态，保留真实 `0%` 指标，严格核验 `code_ref` 文件边界与 Git 行号上限，全量 HTML/JSON 转义与原子写入前置 QA 校验。

## 环境准备

- Python 3.10+
- 本地已配置的配套工具：
  - `tapdb-data-analysis`（位于 `~/.agents/skills/tapdb-data-analysis/scripts/tapdb_query.py`），并配置 `TAPDB_MCP_KEY_CN` 或 `TAPDB_MCP_KEY_SG`
  - `taptap-cli`（可选，用于拉取 TapTap 小游戏宏观指标与玩家评价）

## 快速上手

1. **在仓库外配置 TapDB 密钥**（参考 `.env.example`）：

```bash
mkdir -p ~/.config/game-analytics-master
cp .env.example ~/.config/game-analytics-master/env
# 编辑 ~/.config/game-analytics-master/env 填入你的 TAPDB_MCP_KEY_CN / TAPDB_MCP_KEY_SG
```

2. **创建单款游戏配置**（`configs/*.json` 默认已被 `.gitignore` 忽略，仅模板入库）：

```bash
cp configs/game.template.json configs/<game-slug>.json
```

3. **运行每日早报或实时巡检**：

```bash
python3 scripts/collect.py --config configs/<game-slug>.json --mode daily
python3 scripts/collect.py --config configs/<game-slug>.json --mode alert --notify
```

4. **渲染交互式网页报告**：

```bash
# 完全离线单文件 ECharts 版（对外分享可追加 --redact）
python3 scripts/render_report.py \
  --snapshot ~/.local/share/game-analytics-master/<game-slug>/<game-slug>-YYYY-MM-DD-snapshot.json \
  --diagnosis ~/.local/share/game-analytics-master/<game-slug>/<game-slug>-YYYY-MM-DD-diagnosis.json \
  --format offline \
  --out ~/.local/share/game-analytics-master/<game-slug>/<game-slug>-YYYY-MM-DD.html
```

## 完整脱敏示例（失重赛车）

- **在线网页交互式演示（免安装直接看效果）**：https://yangtzehina.github.io/game-analytics-master/

[![在线交互式报告演示](docs/preview.png)](https://yangtzehina.github.io/game-analytics-master/)

仓库内置了基于真实数据分析流程脱敏的 [`examples/gravity-racer/`](examples/gravity-racer/README.md) 完整示例（含配置、静态快照与四级证据诊断 JSON），无需配置 API Key 即可直接本地渲染体验双形态报告：

```bash
python3 scripts/render_report.py \
  --snapshot examples/gravity-racer/snapshot.example.json \
  --diagnosis examples/gravity-racer/diagnosis.example.json \
  --format offline \
  --out /tmp/gravity-racer-demo-offline.html
```

## 安全与隐私约定

- 所有私有游戏配置（`/configs/*` 除 `game.template.json` 外）、密钥文件（`.env` / `env` / `*.key`）、运行日志、快照、状态文件与生成的 HTML 报告均默认被 `.gitignore` 忽略，不会随代码提交。
- 对外展示或公开分享分析报告时，请务必加上 `--redact` 参数重新渲染。

## 单元测试

```bash
python3 -m unittest discover -s tests -v
```
