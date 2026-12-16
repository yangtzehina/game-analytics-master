---
name: game-analytics-master
description: >
  游戏数据分析大师 Skill（零服务端静态交互报告 + 双轨自动巡检）。
  当用户要求进行游戏数据分析、查看每日数据早报、做核心异动巡检（次留跌落/某时间点登录数过低/魔鬼关卡/慢加载/版本回归）、
  对比不同 build_id 表现、结合 TapDB 埋点 + TapTap 宏观指标 + 玩家差评 + 本地代码定位并指导改游戏，
  或生成可离线双击打开的单文件 HTML 数据分析网页报告时使用。
---

# Game Analytics Master

零服务端游戏数据分析与调优工作流：**分析时刻凝固静态快照 + 确定性规则双轨巡检 + 双源留存并列核对 + 代码库定位 + 单文件交互式网页报告。**

## 双轨运行模式

默认数据与报告输出目录由配置文件 `output_dir` 指定（不写入 Skill 目录），默认读取 `~/.config/game-analytics-master/env` 中的 `TAPDB_MCP_KEY_CN` / `TAPDB_MCP_KEY_SG`。

### 1. 定时早报模式（`--mode daily`）
每天固定时间（如 08:00）拉取**截至昨天完整日**的数据，生成日报：
```bash
python3 ~/.agents/skills/game-analytics-master/scripts/collect.py \
  --config ~/.agents/skills/game-analytics-master/configs/<game-slug>.json \
  --mode daily
```

### 2. 核心规则巡检模式（`--mode alert`）
白天分时静默巡检（包含今日实时时点下限与完整小时同比/环比暴跌检查）；支持 `last_observed` 与 `last_delivered` 状态分离（未加 `--notify` 不消耗推送冷却）、严重度升级穿透冷却（`P1 → P0`）、恶化 ≥ 20% 重报、严格状态机恢复（仅 `FIRING → HEALTHY` 发恢复，`UNKNOWN` / 采集超时保留状态），以及 `--dry-run` 预演：
```bash
python3 ~/.agents/skills/game-analytics-master/scripts/collect.py \
  --config ~/.agents/skills/game-analytics-master/configs/<game-slug>.json \
  --mode alert \
  --notify
```
CLI 输出同时提供 `health_status`（`critical` / `warning` / `ok`）、`active_alert_count`（持续生效全部告警）与 `new_alert_count`（本轮新触发告警），冷却期内的持续告警仍会反映在健康状态与 HTML 报告中。

---

## AI 大师分析规范（四级证据分级 · 严禁幻觉）

1. **四级证据显式区分**：每条诊断结论必须标注属于哪一类，严禁把推论写成既成事实：
   - **已观测事实**：直接来自 `snapshot.json` 真实窗口与分母的数据（含完整窗口天数、是否 `partial_tracking_coverage`）；
   - **统计推断**：基于样本的 Wilson 区间、对比基线结论（需注明聚合事件级别区间受同设备重复尝试相关性影响，及双源 `population_comparable` 状态）；
   - **原因假设**：结合玩家差评或代码逻辑做出的归因推断；
   - **产品目标**：`verify_metric` 中的预期目标值，须标明目标样本量与验收周期。
2. **口径要素**：
   - 有序漏斗走 TapDB `funnel` 模型（`ordered_cohort_1d_window`）；缺必选事件或步数不一致直接报错，不静默删步补零；
   - 分段/关卡完成占比走已结算结局占比口径（`settled_outcome_ratio_total_times`，标注尝试次数与涉及设备下限）；
   - 任何转化率/通过率必须附 **分子 / 分母**、**95% Wilson 置信区间**（含事件级独立性提示）与 **实际时间窗 / `build_id`**。
3. **三方交叉核对**：定量（TapDB + TapTap 并列观察，标注是否同一 `latest_common_date` 与新增规模比）+ 定性（`taptap_cli.reviews` 区分新发与修改）+ 代码（严格核对 `meta.code_context.verified_refs` 与行号范围，不以文件存在代替逻辑核对）。
4. **可执行改法**：每条行动项包含 **优先级（P0/P1/P2）→ 四级证据区分说明 → 已校验代码路径 → 具体改法 → 目标与验收周期**。

---

## 渲染网页报告（支持双格式与脱敏导出）

1. **Antigravity 交互式侧栏 Artifact（对话内直接点开预览）**：
```bash
python3 ~/.agents/skills/game-analytics-master/scripts/render_report.py \
  --snapshot ~/.local/share/game-analytics-master/<game-slug>/<game-slug>-YYYY-MM-DD-snapshot.json \
  --diagnosis ~/.local/share/game-analytics-master/<game-slug>/<game-slug>-YYYY-MM-DD-diagnosis.json \
  --format artifact \
  --out "<ArtifactDirectory>/<game-slug>-analytics-report.html"
```

2. **完全离线单文件 ECharts 版（可加 `--redact` 脱敏玩家名/链接与本地仓库路径）**：
```bash
python3 ~/.agents/skills/game-analytics-master/scripts/render_report.py \
  --snapshot ~/.local/share/game-analytics-master/<game-slug>/<game-slug>-YYYY-MM-DD-snapshot.json \
  --diagnosis ~/.local/share/game-analytics-master/<game-slug>/<game-slug>-YYYY-MM-DD-diagnosis.json \
  --format offline \
  --out ~/.local/share/game-analytics-master/<game-slug>/<game-slug>-YYYY-MM-DD.html
```

---

## 单元测试与新游戏接入

- 运行回归测试：
```bash
python3 -m unittest discover -s ~/.agents/skills/game-analytics-master/tests -v
```
- 接入新游戏：复制 `configs/game.template.json` 为 `configs/<slug>.json`，填写 `timezone`、`metrics`（`load` / `session` 事件与单位、`build_dimension`）、`tapdb`、`taptap_cli`、`code_repo`、`rules` 与 `notify`。若游戏尚未上报自定义漏斗，可先置空 `funnel_events` 仅跑宏观指标与留存巡检。
