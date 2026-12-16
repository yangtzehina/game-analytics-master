# 失重赛车（Gravity Racer）脱敏完整示例

> **在线交互式网页演示（Live Demo）**：https://yangtzehina.github.io/game-analytics-master/

[![在线交互式报告演示](../../docs/preview.png)](https://yangtzehina.github.io/game-analytics-master/)

本目录提供一套基于《失重赛车：都市超跑自由驾驶》脱敏后的完整示例文件，便于直接体验交互式 HTML 报告渲染效果，并对照配置自己的游戏。

> 所有真实 `project_id`、`client_id`、`dev_id`、`app_id`、本地仓库路径、真实 `build_id`、玩家账号/设备型号及原文链接均已清零或脱敏。

## 目录说明

- `config.example.json`：完整游戏配置示例（包含主漏斗、独立教学子漏斗、分段结局占比、高败率玩法、耗时分位数、双轨告警阈值与分级冷却）
- `snapshot.example.json`：确定性规则采集输出的脱敏静态快照
- `diagnosis.example.json`：符合四级证据分级（`[已观测事实]` / `[统计推断]` / `[原因假设]` / `[产品目标]`）与代码定位规范的 AI 诊断 JSON

## 本地直接试跑渲染

```bash
# 1. 生成完全离线单文件 ECharts 报告（浏览器直接打开）
python3 scripts/render_report.py \
  --snapshot examples/gravity-racer/snapshot.example.json \
  --diagnosis examples/gravity-racer/diagnosis.example.json \
  --format offline \
  --out /tmp/gravity-racer-demo-offline.html

# 2. 生成轻量交互式 Artifact 版（对外分享可追加 --redact）
python3 scripts/render_report.py \
  --snapshot examples/gravity-racer/snapshot.example.json \
  --diagnosis examples/gravity-racer/diagnosis.example.json \
  --format artifact \
  --out /tmp/gravity-racer-demo-artifact.html
```
