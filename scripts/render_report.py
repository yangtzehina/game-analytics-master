#!/usr/bin/env python3
"""Render interactive HTML analytics reports in offline (ECharts) or Antigravity artifact (Tailwind+SVG) format."""

from __future__ import annotations

import argparse
import copy
import html
import json
import os
import re
import time
from pathlib import Path
from typing import Any

SKILL_DIR = Path(__file__).resolve().parent.parent
ECHARTS_PATH = SKILL_DIR / "assets" / "vendor" / "echarts.min.js"

SHARED_JS_HELPERS = r"""
  const esc = s => String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
  const safeNum = (v, fallback = 0) => {
    if (v === null || v === undefined || v === "") return fallback;
    const n = Number(v);
    return Number.isFinite(n) ? n : fallback;
  };
  const safeUrl = u => /^https?:\/\//i.test(String(u || "").trim()) ? esc(String(u).trim()) : "";
  const fmtCi = ci => (Array.isArray(ci) && ci[0] != null && ci[1] != null) ? `${safeNum(ci[0])}%~${safeNum(ci[1])}%` : "-";
  const fmtLocalDate = (unixSec, tzName) => {
    const ts = Number(unixSec || 0);
    if (!Number.isFinite(ts) || ts <= 0) return "";
    try {
      return new Intl.DateTimeFormat("sv-SE", { timeZone: tzName || "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date(ts * 1000));
    } catch (_) {
      return new Date(ts * 1000).toISOString().slice(0, 10);
    }
  };
"""

OFFLINE_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>__PAGE_TITLE__</title>
<style>
  :root {
    --bg: #0b0f19; --card: #121826; --card2: #171f31; --border: #232d42;
    --text: #e5e7eb; --muted: #94a3b8; --p0: #ef4444; --p1: #f59e0b;
    --p2: #3b82f6; --ok: #10b981; --accent: #38bdf8;
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: var(--text); font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", sans-serif; line-height: 1.5; }
  .wrap { max-width: 1280px; margin: 0 auto; padding: 20px 16px 48px; }
  .header { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px; padding: 18px 20px; background: var(--card); border: 1px solid var(--border); border-radius: 14px; margin-bottom: 16px; }
  .header h1 { margin: 0; font-size: 20px; font-weight: 700; }
  .meta-line { color: var(--muted); font-size: 13px; margin-top: 4px; }
  .badges { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
  .pill { display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; border: 1px solid var(--border); background: var(--card2); }
  .pill.p0 { background: rgba(239,68,68,.16); color: #fca5a5; border-color: rgba(239,68,68,.4); }
  .pill.p1 { background: rgba(245,158,11,.16); color: #fcd34d; border-color: rgba(245,158,11,.4); }
  .pill.p2 { background: rgba(59,130,246,.16); color: #93c5fd; border-color: rgba(59,130,246,.4); }
  .pill.ok { background: rgba(16,185,129,.16); color: #6ee7b7; border-color: rgba(16,185,129,.4); }
  .section-title { font-size: 15px; font-weight: 700; margin: 20px 0 10px; color: #f8fafc; }
  .grid-kpi { display: grid; grid-template-columns: repeat(auto-fit, minmax(185px, 1fr)); gap: 12px; }
  .kpi { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px; }
  .kpi .k-label { font-size: 12px; color: var(--muted); }
  .kpi .k-val { font-size: 22px; font-weight: 700; margin: 6px 0 4px; color: #fff; white-space: nowrap; }
  .kpi .k-sub { font-size: 12px; color: var(--muted); }
  .alerts-list { display: grid; gap: 10px; }
  .alert-item { background: var(--card); border: 1px solid var(--border); border-left-width: 4px; border-radius: 10px; padding: 12px 14px; display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; }
  .alert-item.P0 { border-left-color: var(--p0); }
  .alert-item.P1 { border-left-color: var(--p1); }
  .alert-item.P2 { border-left-color: var(--p2); }
  .alert-item.OK { border-left-color: var(--ok); }
  .alert-title { font-weight: 600; font-size: 14px; }
  .alert-ev { font-size: 12px; color: var(--muted); margin-top: 3px; }
  .alert-metric { font-family: ui-monospace, monospace; font-size: 14px; font-weight: 700; white-space: nowrap; }
  .grid-charts { display: grid; grid-template-columns: repeat(auto-fit, minmax(460px, 1fr)); gap: 14px; }
  @media (max-width: 640px) { .grid-charts { grid-template-columns: 1fr; } }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px; }
  .card h3 { margin: 0 0 10px; font-size: 14px; font-weight: 600; color: #f1f5f9; }
  .chart { width: 100%; height: 300px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { padding: 9px 10px; border-bottom: 1px solid var(--border); text-align: left; }
  th { color: var(--muted); font-weight: 600; font-size: 12px; }
  td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
  .table-wrap { overflow-x: auto; }
  .diag-summary { background: rgba(56,189,248,.10); border: 1px solid rgba(56,189,248,.28); border-radius: 12px; padding: 14px 16px; margin-bottom: 12px; font-size: 14px; }
  .actions-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 12px; }
  .action-card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px; }
  .action-card h4 { margin: 8px 0 6px; font-size: 14px; color: #fff; }
  .action-row { font-size: 12px; color: var(--muted); margin-top: 6px; }
  .action-row strong { color: #cbd5e1; }
  code { background: #1e293b; color: #7dd3fc; padding: 1px 5px; border-radius: 4px; font-size: 12px; }
  .filter-bar { display: flex; gap: 8px; margin-bottom: 10px; flex-wrap: wrap; }
  .btn { background: var(--card2); color: var(--muted); border: 1px solid var(--border); padding: 5px 12px; border-radius: 8px; cursor: pointer; font-size: 12px; font-weight: 600; }
  .btn.active { color: #fff; border-color: var(--accent); background: rgba(56,189,248,.15); }
  .review-list { display: grid; gap: 8px; min-height: 320px; max-height: 440px; overflow-y: auto; align-content: start; }
  .review-item { background: var(--card2); border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; font-size: 13px; }
  .review-head { display: flex; justify-content: space-between; gap: 8px; color: var(--muted); font-size: 12px; margin-bottom: 4px; flex-wrap: wrap; }
  .stars { color: #fbbf24; font-weight: 700; }
  .stars.low { color: #f87171; }
  a { color: var(--accent); text-decoration: none; }
</style>
</head>
<body>
<div class="wrap">
  <div class="header">
    <div>
      <h1 id="hdr-title">Game Analytics Report</h1>
      <div class="meta-line" id="hdr-meta"></div>
    </div>
    <div class="badges" id="hdr-badges"></div>
  </div>
  <div class="section-title">核心指标概览</div>
  <div class="grid-kpi" id="kpi-grid"></div>
  <div class="section-title">规则巡检与数据异动</div>
  <div class="alerts-list" id="alerts-list"></div>
  <div class="section-title">交互式行为与趋势图表</div>
  <div class="grid-charts" id="charts-grid">
    <div class="card"><h3 id="title-funnel">有序主漏斗</h3><div id="chart-funnel" class="chart"></div></div>
    <div class="card" id="card-subfunnels" style="display:none"><h3 id="title-subfunnels">独立子漏斗</h3><div id="chart-subfunnels" class="chart"></div></div>
    <div class="card"><h3 id="title-seg">分段结局通过 vs 跳过</h3><div id="chart-tut" class="chart"></div></div>
    <div class="card"><h3 id="title-trend">近 N 日宏观趋势（完整日 / 已结算次留）</h3><div id="chart-trend" class="chart"></div></div>
    <div class="card"><h3>玩法失败归因 &amp; 消费 &amp; 里程碑（带单位）</h3><div id="chart-breakdown" class="chart"></div></div>
  </div>
  <div class="section-title">版本对比（按配置版本字段）</div>
  <div class="card table-wrap" id="builds-wrap"></div>
  <div class="section-title">AI 大师诊断与改游戏行动清单</div>
  <div id="diagnosis-wrap"></div>
  <div class="section-title">TapTap 玩家评价</div>
  <div class="card">
    <div class="filter-bar" id="review-filters">
      <button class="btn active" data-filter="all">全部</button>
      <button class="btn" data-filter="low">差评 (1-2★)</button>
      <button class="btn" data-filter="high">好评 (4-5★)</button>
    </div>
    <div class="review-list" id="review-list"></div>
  </div>
</div>

<script id="dashboard-data" type="application/json">__DASHBOARD_JSON__</script>
<script>__ECHARTS_INLINE__</script>
<script>
(function() {
  __SHARED_HELPERS__
  const payload = JSON.parse(document.getElementById("dashboard-data").textContent);
  const snap = payload.snapshot || {};
  const diag = payload.diagnosis || null;
  const refCheck = payload.ref_check || { verified: [], unverified: [] };
  const meta = snap.meta || {};
  const tzName = meta.timezone || "Asia/Shanghai";
  const cv = meta.config_view || {};
  const codeCtx = meta.code_context || {};
  const tapdb = snap.tapdb || {};
  const taptap = snap.taptap_cli || {};
  const activeAlerts = snap.all_triggered_alerts ?? snap.alerts ?? [];
  const newAlerts = snap.alerts ?? [];
  const suppressed = snap.suppressed_alerts ?? [];
  const recovered = snap.recovered_alerts || [];
  const errors = snap.errors || [];
  const xcheck = snap.retention_crosscheck || {};
  const newIds = new Set(newAlerts.map(a => a.rule_id));
  const supIds = new Set(suppressed.map(a => a.rule_id));

  document.getElementById("hdr-title").textContent = (meta.game_name || "游戏数据分析") + " · 诊断报告";
  const codeTag = codeCtx.commit ? ` ｜ 代码: ${codeCtx.ref}@${codeCtx.commit}` : "";
  const redactTag = meta.redacted ? " ｜ 已脱敏" : "";
  document.getElementById("hdr-meta").textContent =
    `时间窗: ${meta.start_date || "-"} ~ ${meta.end_date || "-"} ｜ 模式: ${(meta.mode || "daily").toUpperCase()}${codeTag}${redactTag} ｜ 生成: ${(meta.generated_at || "").replace("T", " ").slice(0, 19)}`;

  const p0c = activeAlerts.filter(a => a.severity === "P0").length;
  const p1c = activeAlerts.filter(a => a.severity === "P1").length;
  const p2c = activeAlerts.filter(a => a.severity === "P2").length;
  const healthy = activeAlerts.length === 0 && errors.length === 0;
  document.getElementById("hdr-badges").innerHTML = [
    `<span class="pill">${esc((meta.mode || "daily").toUpperCase())}</span>`,
    p0c > 0 ? `<span class="pill p0">P0 告警 ${safeNum(p0c)}</span>` : "",
    p1c > 0 ? `<span class="pill p1">P1 告警 ${safeNum(p1c)}</span>` : "",
    p2c > 0 ? `<span class="pill p2">P2 告警 ${safeNum(p2c)}</span>` : "",
    suppressed.length > 0 ? `<span class="pill">冷却中 ${safeNum(suppressed.length)}</span>` : "",
    errors.length > 0 ? `<span class="pill p1">采集错误 ${safeNum(errors.length)}</span>` : "",
    recovered.length > 0 ? `<span class="pill ok">已恢复 ${safeNum(recovered.length)}</span>` : "",
    healthy ? `<span class="pill ok">核心指标正常</span>` : ""
  ].join("");

  document.getElementById("title-funnel").textContent = `有序主漏斗（${tapdb.funnel_methodology || "ordered"}）`;
  document.getElementById("title-seg").textContent = `${cv.segment_title || "分段结局占比"}（警戒线 ${safeNum(cv.segment_pass_threshold_pct, 60)}%）`;

  const metrics = taptap.metrics || {};
  const devSummary = (metrics.mini_device || {}).summary || {};
  const retSummary = (metrics.mini_ret || {}).summary || {};
  const convSeries = ((metrics.mini_conversion || {}).series || []).filter(r => (r.values || {}).mini_app_start_rate != null && (!meta.today_date || String(r.timestamp || "") < meta.today_date));
  const latestConv = convSeries.length ? convSeries[convSeries.length - 1] : null;
  const convSummary = (metrics.mini_conversion || {}).summary || {};
  const durSummary = (metrics.mini_duration || {}).summary || {};
  const durations = tapdb.durations || {};
  const loadEv = cv.load_event || "load_done";
  const sessEv = cv.session_event || "session";
  const loadDur = durations[loadEv] || durations.load_done || {};
  const sessDur = durations[sessEv] || durations.session || {};
  const loadMedMs = loadDur.median_ms ?? (loadDur.median != null ? (loadDur.unit === "s" ? safeNum(loadDur.median) * 1000 : safeNum(loadDur.median)) : null);
  const loadAvgMs = loadDur.avg_ms ?? (loadDur.avg != null ? (loadDur.unit === "s" ? safeNum(loadDur.avg) * 1000 : safeNum(loadDur.avg)) : null);
  const loadMinMs = loadDur.min != null ? (loadDur.unit === "s" ? safeNum(loadDur.min) * 1000 : safeNum(loadDur.min)) : null;
  const bury = tapdb.bury_window || {};
  const activeRows = tapdb.active || [];
  const latestAct = activeRows.length ? activeRows[activeRows.length - 1] : {};
  const ttRet = xcheck.taptap_latest;
  const tbRet = xcheck.tapdb_latest;
  const retBaseTxt = xcheck.taptap_baseline_avg_pct != null ? `基线 ${xcheck.taptap_baseline_avg_pct}%` : `均值 ${xcheck.taptap_avg_pct ?? retSummary.ret_new_active_device_rate_a1d ?? "-"}%`;
  const retScopeTxt = xcheck.population_comparable === false ? "（人群规模差异大，并列观察）" : "";

  const kpis = [
    { label: "日均活跃 / 新增 (TapTap)", val: `${devSummary.active_device_num ?? "-"} / ${devSummary.new_active_device_num ?? "-"}`, sub: `TapDB ${latestAct.date || "-"} DAU: ${latestAct.dau ?? "-"} (新 ${latestAct.dau_new ?? "-"})` },
    { label: "双源次日留存 (D1)", val: ttRet ? `${ttRet.d1_pct}%` : (tbRet ? `${tbRet.d1_pct}%` : "-"), sub: `TapTap ${retBaseTxt} ｜ TapDB ${tbRet ? tbRet.date + " " + tbRet.d1_pct + "%" : "-"}${retScopeTxt}` },
    { label: "小游戏启动率", val: latestConv ? `${latestConv.values.mini_app_start_rate}%` : "-", sub: `区间平均启动率: ${convSummary.mini_app_start_rate ?? "-"}%` },
    { label: `加载中位数 (${loadEv})`, val: loadMedMs != null ? `${(safeNum(loadMedMs) / 1000).toFixed(1)}s` : "-", sub: loadAvgMs != null ? `均值 ${(safeNum(loadAvgMs) / 1000).toFixed(1)}s ｜ 最快 ${((safeNum(loadMinMs)) / 1000).toFixed(1)}s` : "无数据" },
    { label: "TapTap 日均游戏时长", val: `${durSummary.spend_duration_min_avg ?? "-"} 分钟`, sub: sessDur.median != null ? `${cv.session_label || ("TapDB " + sessEv)} 中位数 ${Math.round(safeNum(sessDur.median))}${sessDur.unit || "s"}` : "无数据" },
    { label: "TapDB 埋点入库", val: `${bury.totalStore ?? "-"} / ${bury.totalReceive ?? "-"}`, sub: `失败 ${bury.totalStoreFail ?? 0} ｜ 异常 ${bury.totalStoreMistake ?? 0}` }
  ];
  document.getElementById("kpi-grid").innerHTML = kpis.map(k =>
    `<div class="kpi"><div class="k-label">${esc(k.label)}</div><div class="k-val">${esc(k.val)}</div><div class="k-sub">${esc(k.sub)}</div></div>`
  ).join("");

  const alertsEl = document.getElementById("alerts-list");
  const alertHtml = [];
  if (errors.length) {
    alertHtml.push(`<div class="alert-item P1"><div><span class="pill p1">采集异常</span><div class="alert-title" style="margin-top:6px">存在 ${safeNum(errors.length)} 项数据源采集报错</div><div class="alert-ev">${esc(errors.map(e => `${e.source}: ${e.error}`).slice(0, 4).join(" | "))}</div></div><div class="alert-metric">${safeNum(errors.length)} errors</div></div>`);
  }
  recovered.forEach(r => alertHtml.push(`
    <div class="alert-item OK">
      <div><span class="pill ok">已恢复 RECOVERED</span><div class="alert-title" style="margin-top:6px">${esc(r.title)}</div><div class="alert-ev">上次指标: ${esc(r.previous_metric || "-")}</div></div>
      <div class="alert-metric">已恢复</div>
    </div>`));
  activeAlerts.forEach(a => {
    const stateTag = supIds.has(a.rule_id) ? " · 冷却中" : (newIds.has(a.rule_id) && meta.mode === "alert" ? " · 本轮新增" : "");
    alertHtml.push(`
    <div class="alert-item ${esc(a.severity)}">
      <div><span class="pill ${esc((a.severity || "p2").toLowerCase())}">${esc(a.severity)} · ${esc(a.category)}${esc(stateTag)}</span><div class="alert-title" style="margin-top:6px">${esc(a.title)}</div><div class="alert-ev">${esc(a.evidence)}</div></div>
      <div class="alert-metric">${esc(a.metric || "")}</div>
    </div>`);
  });
  alertsEl.innerHTML = alertHtml.length ? alertHtml.join("") : `<div class="card" style="color:var(--ok)">当前巡检规则全部正常，未触发红线告警。</div>`;

  const charts = [];
  function mkChart(id, option) {
    const el = document.getElementById(id);
    if (!el || typeof echarts === "undefined") return;
    const c = echarts.init(el);
    c.setOption(option);
    charts.push(c);
  }

  const funnel = tapdb.funnel || [];
  const tipPos = (point, params, dom, rect, size) => {
    const [x, y] = point;
    const [w, h] = size.contentSize;
    return [Math.max(8, Math.min(x - w - 16, size.viewSize[0] - w - 8)), Math.max(8, y - h - 16)];
  };
  mkChart("chart-funnel", {
    tooltip: { trigger: "axis", confine: true, transitionDuration: 0, position: tipPos, formatter: params => {
      const f = funnel[params[0].dataIndex];
      return `${esc(f.label)} (${esc(f.event)})<br/>设备数: <b>${safeNum(f.devices)}</b><br/>占首步: ${f.pct_of_top != null ? safeNum(f.pct_of_top) + "%" : "-"} (95% CI ${esc(fmtCi(f.ci95_of_top))})<br/>较上一步: ${f.pct_of_prev != null ? safeNum(f.pct_of_prev) + "%" : "-"}`;
    }},
    grid: { left: 100, right: 75, top: 16, bottom: 26 },
    xAxis: { type: "value", splitLine: { lineStyle: { color: "#1e293b" } }, axisLabel: { color: "#94a3b8" } },
    yAxis: { type: "category", inverse: true, data: funnel.map(f => String(f.label || f.event || "")), axisLabel: { color: "#cbd5e1", fontSize: 12 } },
    series: [{ type: "bar", data: funnel.map(f => ({ value: safeNum(f.devices), itemStyle: { color: safeNum(f.pct_of_top, 100) < 25 ? "#f59e0b" : "#38bdf8", borderRadius: [0, 6, 6, 0] } })), label: { show: true, position: "right", color: "#e5e7eb", formatter: p => { const f = funnel[p.dataIndex]; return `${safeNum(f.devices)} (${f.pct_of_top != null ? safeNum(f.pct_of_top) + "%" : "-"})`; } } }]
  });

  const subFunnels = (tapdb.sub_funnels || []).filter(sf => (sf.steps || []).length);
  if (subFunnels.length) {
    const sf = subFunnels[0];
    document.getElementById("card-subfunnels").style.display = "";
    document.getElementById("title-subfunnels").textContent = `${sf.title || "独立子漏斗"}（自身 100% 起点）`;
    const sfSteps = sf.steps || [];
    mkChart("chart-subfunnels", {
      tooltip: { trigger: "axis", confine: true, transitionDuration: 0, position: tipPos, formatter: params => {
        const f = sfSteps[params[0].dataIndex];
        return `${esc(f.label)} (${esc(f.event)})<br/>设备数: <b>${safeNum(f.devices)}</b><br/>占子漏斗首步: ${f.pct_of_top != null ? safeNum(f.pct_of_top) + "%" : "-"} (95% CI ${esc(fmtCi(f.ci95_of_top))})`;
      }},
      grid: { left: 100, right: 75, top: 16, bottom: 26 },
      xAxis: { type: "value", splitLine: { lineStyle: { color: "#1e293b" } }, axisLabel: { color: "#94a3b8" } },
      yAxis: { type: "category", inverse: true, data: sfSteps.map(f => String(f.label || f.event || "")), axisLabel: { color: "#cbd5e1", fontSize: 12 } },
      series: [{ type: "bar", data: sfSteps.map(f => ({ value: safeNum(f.devices), itemStyle: { color: safeNum(f.pct_of_top, 100) < 25 ? "#f59e0b" : "#a855f7", borderRadius: [0, 6, 6, 0] } })), label: { show: true, position: "right", color: "#e5e7eb", formatter: p => { const f = sfSteps[p.dataIndex]; return `${safeNum(f.devices)} (${f.pct_of_top != null ? safeNum(f.pct_of_top) + "%" : "-"})`; } } }]
    });
  }

  const segs = tapdb.segments || [];
  const segThresh = safeNum(cv.segment_pass_threshold_pct, 60);
  mkChart("chart-tut", {
    tooltip: { trigger: "axis", confine: true, transitionDuration: 0, position: tipPos, formatter: params => {
      const s = segs[params[0].dataIndex];
      const devTxt = s.devices != null ? ` ｜ 涉设备 ≥${safeNum(s.devices)}` : "";
      return `${esc(s.label)}<br/>完成次数: ${safeNum(s.passed)} ｜ 跳过次数: ${safeNum(s.skipped)}${esc(devTxt)}<br/>结局完成占比: <b>${safeNum(s.pass_rate)}%</b> (参考 CI ${esc(fmtCi(s.ci95))})`;
    }},
    legend: { data: ["完成次数", "跳过次数", "完成占比%"], textStyle: { color: "#94a3b8" }, top: 0 },
    grid: { left: 45, right: 45, top: 36, bottom: 38 },
    xAxis: { type: "category", data: segs.map(s => String(s.label || "")), axisLabel: { color: "#cbd5e1", fontSize: 11 } },
    yAxis: [{ type: "value", name: "次数", splitLine: { lineStyle: { color: "#1e293b" } }, axisLabel: { color: "#94a3b8" } }, { type: "value", name: "%", min: 0, max: 100, splitLine: { show: false }, axisLabel: { color: "#94a3b8" } }],
    series: [
      { name: "完成次数", type: "bar", stack: "s", data: segs.map(s => safeNum(s.passed)), itemStyle: { color: "#10b981" } },
      { name: "跳过次数", type: "bar", stack: "s", data: segs.map(s => safeNum(s.skipped)), itemStyle: { color: "#ef4444" } },
      { name: "完成占比%", type: "line", yAxisIndex: 1, data: segs.map(s => s.pass_rate != null ? safeNum(s.pass_rate) : null), itemStyle: { color: "#fbbf24" }, lineStyle: { width: 2.5 }, markLine: { silent: true, symbol: ["none", "none"], label: { position: "insideEndTop", formatter: "警戒线 {c}%", color: "#fca5a5", fontSize: 11 }, lineStyle: { color: "#ef4444", type: "dashed" }, data: [{ yAxis: segThresh }] } }
    ]
  });

  const settledCutoff = xcheck.settled_cutoff || null;
  const devSeries = (metrics.mini_device || {}).series || [];
  const retMap = Object.fromEntries(((metrics.mini_ret || {}).series || []).map(r => [r.timestamp, (r.values || {}).ret_new_active_device_rate_a1d]));
  const convMap = Object.fromEntries(((metrics.mini_conversion || {}).series || []).map(r => [r.timestamp, (r.values || {}).mini_app_start_rate]));
  const dates = devSeries.map(r => r.timestamp);
  const trendEl = document.getElementById("title-trend");
  if (trendEl) trendEl.textContent = `近 ${dates.length || "N"} 日宏观趋势（完整日 / 已结算次留）`;
  mkChart("chart-trend", {
    tooltip: { trigger: "axis", confine: true, transitionDuration: 0 },
    legend: { data: ["活跃设备", "新增设备", "次留%", "启动率%"], textStyle: { color: "#94a3b8" }, top: 0 },
    grid: { left: 45, right: 45, top: 36, bottom: 28 },
    xAxis: { type: "category", data: dates.map(d => String(d).slice(5)), axisLabel: { color: "#cbd5e1" } },
    yAxis: [{ type: "value", name: "设备", splitLine: { lineStyle: { color: "#1e293b" } }, axisLabel: { color: "#94a3b8" } }, { type: "value", name: "%", min: 0, max: 100, splitLine: { show: false }, axisLabel: { color: "#94a3b8" } }],
    series: [
      { name: "活跃设备", type: "bar", data: devSeries.map(r => safeNum((r.values || {}).active_device_num)), itemStyle: { color: "#38bdf8" } },
      { name: "新增设备", type: "bar", data: devSeries.map(r => safeNum((r.values || {}).new_active_device_num)), itemStyle: { color: "#6366f1" } },
      { name: "次留%", type: "line", yAxisIndex: 1, data: dates.map(d => (retMap[d] != null && (!settledCutoff || d <= settledCutoff)) ? safeNum(retMap[d]) : null), itemStyle: { color: "#f59e0b" } },
      { name: "启动率%", type: "line", yAxisIndex: 1, data: dates.map(d => (convMap[d] != null && (!meta.today_date || d < meta.today_date)) ? safeNum(convMap[d]) : null), itemStyle: { color: "#10b981" } }
    ]
  });

  const bdItems = [];
  (tapdb.mode_fail_reasons || []).forEach(r => bdItems.push({ name: `${cv.mode_fail_title || "失败"}:${r.label} (次)`, unit: "次", val: safeNum(r.count), color: "#ef4444" }));
  (tapdb.economy_breakdown || []).forEach(r => bdItems.push({ name: `${cv.economy_prefix || "购买:"}${r.label} (次)`, unit: "次", val: safeNum(r.count), color: "#38bdf8" }));
  (tapdb.milestones || []).forEach(r => bdItems.push({ name: `${cv.milestone_prefix || "里程碑:"}${r.value} (台设备)`, unit: "台设备", val: safeNum(r.devices), color: "#10b981" }));
  mkChart("chart-breakdown", {
    tooltip: { trigger: "axis", confine: true, transitionDuration: 0, formatter: params => {
      const it = bdItems[params[0].dataIndex];
      return `${esc(it.name)}<br/>数值: <b>${safeNum(it.val)}</b> ${esc(it.unit)}`;
    }},
    grid: { left: 165, right: 48, top: 16, bottom: 26 },
    xAxis: { type: "value", splitLine: { lineStyle: { color: "#1e293b" } }, axisLabel: { color: "#94a3b8" } },
    yAxis: { type: "category", inverse: true, data: bdItems.map(i => String(i.name || "")), axisLabel: { color: "#cbd5e1", fontSize: 12 } },
    series: [{ type: "bar", data: bdItems.map(i => ({ value: safeNum(i.val), itemStyle: { color: i.color, borderRadius: [0, 6, 6, 0] } })), label: { show: true, position: "right", color: "#e5e7eb" } }]
  });
  window.addEventListener("resize", () => charts.forEach(c => c.resize()));

  const builds = tapdb.builds || [];
  const bDim = cv.build_dimension || "build_id";
  const bEvs = cv.build_compare_events || ["launch", "load_done"];
  const bWrap = document.getElementById("builds-wrap");
  if (!builds.length) {
    bWrap.innerHTML = `<div style="color:var(--muted)">暂无 ${esc(bDim)} 分组数据。</div>`;
  } else {
    bWrap.innerHTML = `<table>
      <thead><tr><th>${esc(bDim)}</th><th>活跃窗口</th>${bEvs.map((e, i) => `<th class="num">${esc(e)}${i > 0 ? " (%)" : ""}</th>`).join("")}</tr></thead>
      <tbody>${builds.map(b => {
        const span = b.first_seen_date ? `${esc(b.first_seen_date)}~${esc(b.last_seen_date || b.first_seen_date)}` : "-";
        return `<tr><td><code>${esc(b.build_id)}</code></td><td>${span}</td>${bEvs.map((e, i) => {
          const cnt = esc(safeNum(b[e], 0));
          const rVal = b[e + "_rate"];
          const rateTxt = i > 0 ? ` (${rVal != null ? esc(safeNum(rVal, 0)) : "-"}%)` : "";
          return `<td class="num">${cnt}${rateTxt}</td>`;
        }).join("")}</tr>`;
      }).join("")}</tbody>
    </table>`;
  }

  const dWrap = document.getElementById("diagnosis-wrap");
  if (!diag) {
    dWrap.innerHTML = `<div class="card" style="color:var(--muted)">本次未附加 AI diagnosis.json，仅展示确定性采集与规则告警结果。</div>`;
  } else {
    const actions = diag.actions || [];
    const verN = (refCheck.verified || []).length;
    const unvN = (refCheck.unverified || []).length;
    const refBadge = unvN > 0
      ? `<span class="pill p1" style="margin-left:8px">代码引用：已核验 ${safeNum(verN)} / 待核验 ${safeNum(unvN)} (${esc((refCheck.unverified || []).join(", "))})</span>`
      : `<span class="pill ok" style="margin-left:8px">代码引用：已核验 ${safeNum(verN)}</span>`;
    dWrap.innerHTML = `<div class="diag-summary"><strong>核心结论：</strong>${esc(diag.summary || "")}${refBadge}</div><div class="actions-grid">${actions.map(a => `
      <div class="action-card">
        <span class="pill ${esc((a.priority || "P2").toLowerCase())}">${esc(a.priority || "P2")}</span>
        <h4>${esc(a.title || "")}</h4>
        <div class="action-row"><strong>数据证据：</strong>${esc(a.evidence || "")}</div>
        <div class="action-row"><strong>代码定位：</strong><code>${esc(a.code_ref || "-")}</code></div>
        <div class="action-row"><strong>改法建议：</strong>${esc(a.fix || "")}</div>
        <div class="action-row"><strong>下版本验收：</strong>${esc(a.verify_metric || "")}</div>
      </div>`).join("")}</div>`;
  }

  const reviews = taptap.reviews || [];
  const lowCount = reviews.filter(r => safeNum(r.score) <= 2).length;
  const highCount = reviews.filter(r => safeNum(r.score) >= 4).length;
  const btnAll = document.querySelector('#review-filters [data-filter="all"]');
  const btnLow = document.querySelector('#review-filters [data-filter="low"]');
  const btnHigh = document.querySelector('#review-filters [data-filter="high"]');
  if (btnAll) btnAll.textContent = `全部 (${reviews.length})`;
  if (btnLow) btnLow.textContent = `差评 1-2★ (${lowCount})`;
  if (btnHigh) btnHigh.textContent = `好评 4-5★ (${highCount})`;
  function renderReviews(mode) {
    const list = reviews.filter(r => {
      const s = safeNum(r.score, 0);
      if (mode === "low") return s <= 2;
      if (mode === "high") return s >= 4;
      return true;
    });
    const el = document.getElementById("review-list");
    if (!list.length) { el.innerHTML = `<div style="color:var(--muted);padding:8px">当前筛选下暂无评价。</div>`; return; }
    el.innerHTML = list.map(r => {
      const s = Math.max(0, Math.min(5, safeNum(r.score, 0)));
      const dt = fmtLocalDate(r.updated_time, tzName);
      const createdDt = fmtLocalDate(r.created_time, tzName);
      const timeLabel = (createdDt && dt && createdDt !== dt) ? `${createdDt} 发布 · ${dt} 修改` : dt;
      const link = safeUrl(r.url);
      return `<div class="review-item">
        <div class="review-head">
          <span><span class="stars ${s <= 2 ? "low" : ""}">${"★".repeat(Math.max(1, Math.round(s)))} (${esc(s)}★)</span> · ${esc(r.author || "玩家")} · ${esc(r.device || "未知设备")} · 时长 ${esc(r.played_tips || "-")}</span>
          <span>${esc(timeLabel)} ${r.has_official_comment ? "· 已官方回复" : ""} ${link ? `· <a href="${link}" target="_blank" rel="noopener noreferrer">原文</a>` : ""}</span>
        </div>
        <div>${esc(r.contents || "")}</div>
      </div>`;
    }).join("");
  }
  renderReviews("all");
  document.getElementById("review-filters").addEventListener("click", e => {
    const btn = e.target.closest("button[data-filter]");
    if (!btn) return;
    document.querySelectorAll("#review-filters .btn").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    renderReviews(btn.dataset.filter);
  });
})();
</script>
</body>
</html>
"""

ARTIFACT_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>__PAGE_TITLE__</title>
  <script src="https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"></script>
  <style>
    .tab-btn[aria-selected="true"] {
      background: var(--primary);
      color: var(--primary-foreground);
      border-color: var(--primary);
    }
    .svg-tip {
      position: fixed;
      pointer-events: none;
      z-index: 50;
      display: none;
      max-width: 280px;
    }
  </style>
</head>
<body class="bg-[var(--background)] text-[var(--foreground)] antialiased m-0 p-0">
  <div id="tooltip" class="svg-tip rounded-lg border border-[var(--border)] bg-[var(--card)] px-3 py-2 text-xs shadow-lg space-y-0.5"></div>
  <div class="mx-auto max-w-6xl px-3 sm:px-5 py-4 space-y-5">
    <header class="rounded-xl border border-[var(--border)] bg-[var(--card)] p-4 flex flex-wrap items-center justify-between gap-3">
      <div class="min-w-0">
        <h1 id="hdr-title" class="text-lg sm:text-xl font-bold tracking-tight">Game Analytics Report</h1>
        <p id="hdr-meta" class="text-xs text-[var(--muted-foreground)] mt-1"></p>
      </div>
      <div id="hdr-badges" class="flex flex-wrap items-center gap-2 text-xs font-semibold"></div>
    </header>

    <section>
      <h2 class="text-sm font-bold mb-2.5">核心指标概览</h2>
      <div id="kpi-grid" class="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2.5"></div>
    </section>

    <nav class="flex gap-2 overflow-x-auto whitespace-nowrap pb-1" role="tablist">
      <button class="tab-btn rounded-lg border border-[var(--border)] bg-[var(--card)] px-3 py-1.5 text-xs font-semibold cursor-pointer" data-tab="overview" aria-selected="true">红线异动 &amp; 漏斗</button>
      <button class="tab-btn rounded-lg border border-[var(--border)] bg-[var(--card)] px-3 py-1.5 text-xs font-semibold cursor-pointer" data-tab="tutorial" aria-selected="false">分段表现 &amp; 趋势</button>
      <button class="tab-btn rounded-lg border border-[var(--border)] bg-[var(--card)] px-3 py-1.5 text-xs font-semibold cursor-pointer" data-tab="diagnosis" aria-selected="false">AI 改游戏清单</button>
      <button class="tab-btn rounded-lg border border-[var(--border)] bg-[var(--card)] px-3 py-1.5 text-xs font-semibold cursor-pointer" data-tab="reviews" aria-selected="false">玩家评价 &amp; 版本对比</button>
    </nav>

    <section data-panel="overview" class="space-y-4">
      <div class="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <div class="rounded-xl border border-[var(--border)] bg-[var(--card)] p-4 min-w-0 space-y-4">
          <div>
            <div class="flex items-center justify-between gap-2 mb-3">
              <h3 id="title-funnel" class="text-sm font-semibold">有序主漏斗</h3>
              <span id="sub-funnel" class="text-xs text-[var(--muted-foreground)]"></span>
            </div>
            <div id="chart-funnel" class="w-full overflow-x-auto"></div>
          </div>
          <div id="subfunnels-wrap" class="space-y-3 hidden border-t border-[var(--border)] pt-3"></div>
        </div>
        <div class="rounded-xl border border-[var(--border)] bg-[var(--card)] p-4 min-w-0">
          <div class="flex items-center justify-between gap-2 mb-3">
            <h3 class="text-sm font-semibold">失败归因 &amp; 消费 &amp; 里程碑</h3>
            <span class="text-xs text-[var(--muted-foreground)]">TapDB（标注单位）</span>
          </div>
          <div id="chart-breakdown" class="w-full overflow-x-auto"></div>
        </div>
      </div>
      <div class="rounded-xl border border-[var(--border)] bg-[var(--card)] p-4">
        <h3 class="text-sm font-semibold mb-3">规则巡检与恢复记录</h3>
        <div id="alerts-list" class="grid gap-2.5"></div>
      </div>
    </section>

    <section data-panel="tutorial" class="space-y-4 hidden">
      <div class="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <div class="rounded-xl border border-[var(--border)] bg-[var(--card)] p-4 min-w-0">
          <div class="flex items-center justify-between gap-2 mb-3">
            <h3 id="title-seg" class="text-sm font-semibold">分段结局占比</h3>
            <span class="text-xs text-[var(--muted-foreground)]">按已结算结局计算</span>
          </div>
          <div id="chart-tut" class="w-full overflow-x-auto"></div>
        </div>
        <div class="rounded-xl border border-[var(--border)] bg-[var(--card)] p-4 min-w-0">
          <div class="flex items-center justify-between gap-2 mb-3">
            <h3 class="text-sm font-semibold">宏观趋势（TapTap 小游戏指标）</h3>
            <span class="text-xs text-[var(--muted-foreground)]">仅含完整日/已结算</span>
          </div>
          <div id="chart-trend" class="w-full overflow-x-auto"></div>
        </div>
      </div>
    </section>

    <section data-panel="diagnosis" class="space-y-4 hidden">
      <div id="diag-summary" class="rounded-xl border border-[var(--primary)]/35 bg-[var(--primary)]/10 p-4 text-xs sm:text-sm"></div>
      <div id="diag-actions" class="grid grid-cols-1 md:grid-cols-2 gap-3"></div>
    </section>

    <section data-panel="reviews" class="space-y-4 hidden">
      <div class="rounded-xl border border-[var(--border)] bg-[var(--card)] p-4 overflow-x-auto">
        <h3 class="text-sm font-semibold mb-3">版本对比（按配置版本字段）</h3>
        <div id="builds-table"></div>
      </div>
      <div class="rounded-xl border border-[var(--border)] bg-[var(--card)] p-4">
        <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
          <h3 class="text-sm font-semibold">TapTap 玩家评价</h3>
          <div class="flex gap-1.5" id="rev-filters">
            <button class="rev-btn rounded-lg border border-[var(--primary)] bg-[var(--primary)] text-[var(--primary-foreground)] px-2.5 py-1 text-xs font-semibold cursor-pointer" data-f="all">全部</button>
            <button class="rev-btn rounded-lg border border-[var(--border)] bg-[var(--background)] text-[var(--muted-foreground)] px-2.5 py-1 text-xs font-semibold cursor-pointer" data-f="low">差评 1-2★</button>
            <button class="rev-btn rounded-lg border border-[var(--border)] bg-[var(--background)] text-[var(--muted-foreground)] px-2.5 py-1 text-xs font-semibold cursor-pointer" data-f="mid">中评 3★</button>
            <button class="rev-btn rounded-lg border border-[var(--border)] bg-[var(--background)] text-[var(--muted-foreground)] px-2.5 py-1 text-xs font-semibold cursor-pointer" data-f="high">好评 4-5★</button>
          </div>
        </div>
        <div id="rev-list" class="grid gap-2.5"></div>
      </div>
    </section>
  </div>

  <script id="dashboard-data" type="application/json">__DASHBOARD_JSON__</script>
  <script>
  (function () {
    __SHARED_HELPERS__
    const payload = JSON.parse(document.getElementById("dashboard-data").textContent);
    const snap = payload.snapshot || {};
    const diag = payload.diagnosis || null;
    const refCheck = payload.ref_check || { verified: [], unverified: [] };
    const meta = snap.meta || {};
    const tzName = meta.timezone || "Asia/Shanghai";
    const cv = meta.config_view || {};
    const codeCtx = meta.code_context || {};
    const tapdb = snap.tapdb || {};
    const taptap = snap.taptap_cli || {};
    const activeAlerts = snap.all_triggered_alerts ?? snap.alerts ?? [];
    const newAlerts = snap.alerts ?? [];
    const suppressed = snap.suppressed_alerts ?? [];
    const recovered = snap.recovered_alerts || [];
    const errors = snap.errors || [];
    const xcheck = snap.retention_crosscheck || {};
    const newIds = new Set(newAlerts.map(a => a.rule_id));
    const supIds = new Set(suppressed.map(a => a.rule_id));

    document.getElementById("hdr-title").textContent = (meta.game_name || "游戏数据分析") + " · 诊断报告";
    const codeTag = codeCtx.commit ? ` ｜ 代码: ${codeCtx.ref}@${codeCtx.commit}` : "";
    const redactTag = meta.redacted ? " ｜ 已脱敏" : "";
    document.getElementById("hdr-meta").textContent =
      `窗口: ${meta.start_date || "-"} ~ ${meta.end_date || "-"} ｜ 模式: ${(meta.mode || "daily").toUpperCase()}${codeTag}${redactTag} ｜ 生成: ${(meta.generated_at || "").replace("T", " ").slice(0, 19)}`;

    const p0c = activeAlerts.filter(a => a.severity === "P0").length;
    const p1c = activeAlerts.filter(a => a.severity === "P1").length;
    const p2c = activeAlerts.filter(a => a.severity === "P2").length;
    const healthy = activeAlerts.length === 0 && errors.length === 0;
    document.getElementById("hdr-badges").innerHTML = [
      `<span class="rounded-full border border-[var(--border)] bg-[var(--background)] px-2.5 py-1">${esc((meta.mode || "daily").toUpperCase())}</span>`,
      p0c > 0 ? `<span class="rounded-full border border-[var(--error)]/40 bg-[var(--error)]/15 text-[var(--error)] px-2.5 py-1">P0 告警 ${safeNum(p0c)}</span>` : "",
      p1c > 0 ? `<span class="rounded-full border border-[var(--warning)]/40 bg-[var(--warning)]/15 text-[var(--warning)] px-2.5 py-1">P1 告警 ${safeNum(p1c)}</span>` : "",
      p2c > 0 ? `<span class="rounded-full border border-[var(--primary)]/40 bg-[var(--primary)]/15 text-[var(--primary)] px-2.5 py-1">P2 告警 ${safeNum(p2c)}</span>` : "",
      suppressed.length > 0 ? `<span class="rounded-full border border-[var(--border)] bg-[var(--background)] px-2.5 py-1">冷却中 ${safeNum(suppressed.length)}</span>` : "",
      errors.length > 0 ? `<span class="rounded-full border border-[var(--warning)]/40 bg-[var(--warning)]/15 text-[var(--warning)] px-2.5 py-1">采集错误 ${safeNum(errors.length)}</span>` : "",
      recovered.length > 0 ? `<span class="rounded-full border border-[var(--success)]/40 bg-[var(--success)]/15 text-[var(--success)] px-2.5 py-1">已恢复 ${safeNum(recovered.length)}</span>` : "",
      healthy ? `<span class="rounded-full border border-[var(--success)]/40 bg-[var(--success)]/15 text-[var(--success)] px-2.5 py-1">指标正常</span>` : ""
    ].join("");

    document.getElementById("title-funnel").textContent = `有序主漏斗（${tapdb.funnel_methodology || "ordered"}）`;
    document.getElementById("sub-funnel").textContent = `${meta.start_date || ""} ~ ${meta.end_date || ""}`;
    document.getElementById("title-seg").textContent = `${cv.segment_title || "分段结局占比"}（警戒线 ${safeNum(cv.segment_pass_threshold_pct, 60)}%）`;

    const metrics = taptap.metrics || {};
    const devSummary = (metrics.mini_device || {}).summary || {};
    const retSummary = (metrics.mini_ret || {}).summary || {};
    const convSeries = ((metrics.mini_conversion || {}).series || []).filter(r => (r.values || {}).mini_app_start_rate != null && (!meta.today_date || String(r.timestamp || "") < meta.today_date));
    const latestConv = convSeries.length ? convSeries[convSeries.length - 1] : null;
    const convSummary = (metrics.mini_conversion || {}).summary || {};
    const durSummary = (metrics.mini_duration || {}).summary || {};
    const durations = tapdb.durations || {};
    const loadEv = cv.load_event || "load_done";
    const sessEv = cv.session_event || "session";
    const loadDur = durations[loadEv] || durations.load_done || {};
    const sessDur = durations[sessEv] || durations.session || {};
    const loadMedMs = loadDur.median_ms ?? (loadDur.median != null ? (loadDur.unit === "s" ? safeNum(loadDur.median) * 1000 : safeNum(loadDur.median)) : null);
    const loadAvgMs = loadDur.avg_ms ?? (loadDur.avg != null ? (loadDur.unit === "s" ? safeNum(loadDur.avg) * 1000 : safeNum(loadDur.avg)) : null);
    const loadMinMs = loadDur.min != null ? (loadDur.unit === "s" ? safeNum(loadDur.min) * 1000 : safeNum(loadDur.min)) : null;
    const bury = tapdb.bury_window || {};
    const activeRows = tapdb.active || [];
    const latestAct = activeRows.length ? activeRows[activeRows.length - 1] : {};
    const ttRet = xcheck.taptap_latest;
    const tbRet = xcheck.tapdb_latest;
    const retBaseTxt = xcheck.taptap_baseline_avg_pct != null ? `基线 ${xcheck.taptap_baseline_avg_pct}%` : `均值 ${xcheck.taptap_avg_pct ?? retSummary.ret_new_active_device_rate_a1d ?? "-"}%`;

    const kpis = [
      { label: "日均活跃 / 新增 (TapTap)", val: `${devSummary.active_device_num ?? "-"} / ${devSummary.new_active_device_num ?? "-"}`, sub: `TapDB ${latestAct.date || "-"} DAU ${latestAct.dau ?? "-"}` },
      { label: "双源次留 (D1)", val: ttRet ? `${ttRet.d1_pct}%` : (tbRet ? `${tbRet.d1_pct}%` : "-"), sub: `TapTap ${retBaseTxt} · TapDB ${tbRet ? tbRet.d1_pct + "%" : "-"}` },
      { label: "小游戏启动率", val: latestConv ? `${latestConv.values.mini_app_start_rate}%` : "-", sub: `区间均值 ${convSummary.mini_app_start_rate ?? "-"}%` },
      { label: `加载中位数 (${loadEv})`, val: loadMedMs != null ? `${(safeNum(loadMedMs) / 1000).toFixed(1)}s` : "-", sub: loadAvgMs != null ? `均值 ${(safeNum(loadAvgMs) / 1000).toFixed(1)}s · 最快 ${((safeNum(loadMinMs)) / 1000).toFixed(1)}s` : "无数据" },
      { label: "TapTap 日均游戏时长", val: `${durSummary.spend_duration_min_avg ?? "-"} 分钟`, sub: sessDur.median != null ? `${cv.session_label || sessEv} 中位 ${Math.round(safeNum(sessDur.median))}${sessDur.unit || "s"}` : "无数据" },
      { label: "TapDB 入库", val: `${bury.totalStore ?? "-"} / ${bury.totalReceive ?? "-"}`, sub: `失败 ${bury.totalStoreFail ?? 0} · 异常 ${bury.totalStoreMistake ?? 0}` }
    ];
    document.getElementById("kpi-grid").innerHTML = kpis.map(k => `
      <div class="rounded-xl border border-[var(--border)] bg-[var(--card)] p-3">
        <div class="text-xs text-[var(--muted-foreground)]">${esc(k.label)}</div>
        <div class="text-lg sm:text-xl font-bold mt-1 mb-0.5 tabular-nums">${esc(k.val)}</div>
        <div class="text-xs text-[var(--muted-foreground)]">${esc(k.sub)}</div>
      </div>`).join("");

    const alertCards = [];
    if (errors.length) {
      alertCards.push(`<div class="rounded-lg border border-[var(--warning)]/40 bg-[var(--warning)]/10 p-3 text-xs"><strong class="text-[var(--warning)]">采集异常 (${safeNum(errors.length)})：</strong>${esc(errors.map(e => `${e.source}: ${e.error}`).slice(0, 4).join(" | "))}</div>`);
    }
    recovered.forEach(r => alertCards.push(`
      <div class="rounded-lg border border-[var(--border)] bg-[var(--background)] p-3 flex items-start justify-between gap-3">
        <div class="min-w-0">
          <span class="inline-block rounded-full border border-[var(--success)]/40 text-[var(--success)] bg-[var(--success)]/10 px-2 py-0.5 text-xs font-semibold">RECOVERED</span>
          <div class="text-sm font-semibold mt-1.5">${esc(r.title)}</div>
          <div class="text-xs text-[var(--muted-foreground)] mt-0.5">恢复前: ${esc(r.previous_metric || "-")}</div>
        </div>
        <div class="font-mono text-sm font-bold text-[var(--success)]">已恢复</div>
      </div>`));
    activeAlerts.forEach(a => {
      const cls = a.severity === "P0" ? "border-[var(--error)]/40 text-[var(--error)] bg-[var(--error)]/10" : "border-[var(--warning)]/40 text-[var(--warning)] bg-[var(--warning)]/10";
      const stateTag = supIds.has(a.rule_id) ? " · 冷却中" : (newIds.has(a.rule_id) && meta.mode === "alert" ? " · 本轮新增" : "");
      alertCards.push(`
        <div class="rounded-lg border border-[var(--border)] bg-[var(--background)] p-3 flex items-start justify-between gap-3">
          <div class="min-w-0">
            <span class="inline-block rounded-full border px-2 py-0.5 text-xs font-semibold ${cls}">${esc(a.severity)} · ${esc(a.category)}${esc(stateTag)}</span>
            <div class="text-sm font-semibold mt-1.5">${esc(a.title)}</div>
            <div class="text-xs text-[var(--muted-foreground)] mt-0.5">${esc(a.evidence)}</div>
          </div>
          <div class="font-mono text-sm font-bold whitespace-nowrap">${esc(a.metric || "")}</div>
        </div>`);
    });
    document.getElementById("alerts-list").innerHTML = alertCards.length ? alertCards.join("") : `<div class="text-xs text-[var(--success)]">当前巡检规则全部正常。</div>`;

    const tip = document.getElementById("tooltip");
    function showTipText(text) {
      tip.textContent = "";
      String(text || "").split("\n").forEach((line, idx) => {
        const d = document.createElement("div");
        if (idx === 0) d.className = "font-semibold";
        d.textContent = line;
        tip.appendChild(d);
      });
      tip.style.display = "block";
    }
    function bindTip(svg) {
      if (!svg) return;
      svg.querySelectorAll("[data-tip]").forEach(el => {
        el.style.cursor = "pointer";
        el.addEventListener("mouseenter", () => showTipText(el.getAttribute("data-tip")));
        el.addEventListener("mousemove", e => { tip.style.left = Math.min(window.innerWidth - 290, e.clientX + 12) + "px"; tip.style.top = (e.clientY + 12) + "px"; });
        el.addEventListener("mouseleave", () => { tip.style.display = "none"; });
      });
    }

    function renderHBar(id, rows, maxVal, colorFn, labelFn, tipFn) {
      const el = typeof id === "string" ? document.getElementById(id) : id;
      if (!el) return;
      if (!rows.length) { el.innerHTML = `<div class="text-xs text-[var(--muted-foreground)]">暂无数据</div>`; return; }
      const W = 540, rowH = 34, padL = 160, padR = 84, padT = 8, H = padT + rows.length * rowH + 8;
      const barW = W - padL - padR;
      const safeMax = Math.max(1, safeNum(maxVal, 1));
      const inner = rows.map((r, i) => {
        const y = padT + i * rowH;
        const w = Math.max(2, Math.round((safeNum(r.val, 0) / safeMax) * barW));
        return `<g data-tip="${esc(tipFn(r))}">
          <text x="${padL - 8}" y="${y + 18}" text-anchor="end" fill="var(--foreground)" font-size="12">${esc(r.label)}</text>
          <rect x="${padL}" y="${y + 4}" width="${barW}" height="20" rx="5" fill="var(--border)" opacity="0.35" />
          <rect x="${padL}" y="${y + 4}" width="${w}" height="20" rx="5" fill="${colorFn(r)}" />
          <text x="${padL + w + 6}" y="${y + 18}" fill="var(--foreground)" font-size="12" font-weight="600">${esc(labelFn(r))}</text>
        </g>`;
      }).join("");
      el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" class="w-full h-auto min-w-[420px]">${inner}</svg>`;
      bindTip(el.querySelector("svg"));
    }

    const funnel = (tapdb.funnel || []).map(f => ({ ...f, val: safeNum(f.devices) }));
    const fMax = funnel.length ? Math.max(...funnel.map(f => f.val)) : 1;
    renderHBar("chart-funnel", funnel, fMax, r => safeNum(r.pct_of_top, 100) < 25 ? "var(--warning)" : "var(--chart-1)", r => `${r.val} (${r.pct_of_top != null ? safeNum(r.pct_of_top) + "%" : "-"})`,
      r => `${r.label} (${r.event})\n设备数: ${r.val}\n占首步: ${r.pct_of_top != null ? safeNum(r.pct_of_top) + "%" : "-"} (CI ${fmtCi(r.ci95_of_top)})\n较上步: ${r.pct_of_prev != null ? safeNum(r.pct_of_prev) + "%" : "-"}`);

    const subFunnels = (tapdb.sub_funnels || []).filter(sf => (sf.steps || []).length);
    const sfWrap = document.getElementById("subfunnels-wrap");
    if (subFunnels.length) {
      sfWrap.classList.remove("hidden");
      sfWrap.innerHTML = "";
      subFunnels.forEach(sf => {
        const block = document.createElement("div");
        const hdr = document.createElement("div");
        hdr.className = "flex items-center justify-between gap-2 mb-2";
        const h4 = document.createElement("h4");
        h4.className = "text-xs font-semibold";
        h4.textContent = `${sf.title || "子漏斗"}（独立起点 100%）`;
        hdr.appendChild(h4);
        const chartBox = document.createElement("div");
        chartBox.className = "w-full overflow-x-auto";
        block.appendChild(hdr);
        block.appendChild(chartBox);
        sfWrap.appendChild(block);
        const sfRows = (sf.steps || []).map(f => ({ ...f, val: safeNum(f.devices) }));
        const sfMax = sfRows.length ? Math.max(...sfRows.map(r => r.val)) : 1;
        renderHBar(chartBox, sfRows, sfMax, r => safeNum(r.pct_of_top, 100) < 25 ? "var(--warning)" : "var(--chart-2)", r => `${r.val} (${r.pct_of_top != null ? safeNum(r.pct_of_top) + "%" : "-"})`,
          r => `${r.label} (${r.event})\n设备数: ${r.val}\n占子漏斗首步: ${r.pct_of_top != null ? safeNum(r.pct_of_top) + "%" : "-"} (CI ${fmtCi(r.ci95_of_top)})`);
      });
    }

    const bdRows = [];
    (tapdb.mode_fail_reasons || []).forEach(r => bdRows.push({ label: `${cv.mode_fail_title || "失败"}:${r.label} (次)`, unit: "次", val: safeNum(r.count), color: "var(--error)" }));
    (tapdb.economy_breakdown || []).forEach(r => bdRows.push({ label: `${cv.economy_prefix || "购买:"}${r.label} (次)`, unit: "次", val: safeNum(r.count), color: "var(--chart-1)" }));
    (tapdb.milestones || []).forEach(r => bdRows.push({ label: `${cv.milestone_prefix || "里程碑:"}${r.value} (台设备)`, unit: "台设备", val: safeNum(r.devices), color: "var(--chart-3)" }));
    const bdMax = bdRows.length ? Math.max(...bdRows.map(r => r.val)) : 1;
    renderHBar("chart-breakdown", bdRows, bdMax, r => r.color, r => `${r.val}`, r => `${r.label}\n数值: ${r.val} ${r.unit}`);

    const segs = tapdb.segments || [];
    const tutEl = document.getElementById("chart-tut");
    if (!segs.length) {
      tutEl.innerHTML = `<div class="text-xs text-[var(--muted-foreground)]">暂无分段数据</div>`;
    } else {
      const W = 540, H = 270, padL = 40, padR = 40, padT = 26, padB = 42;
      const cw = W - padL - padR, ch = H - padT - padB, step = cw / segs.length;
      const maxCnt = Math.max(10, ...segs.map(s => Math.max(safeNum(s.passed), safeNum(s.skipped))));
      const thresh = safeNum(cv.segment_pass_threshold_pct, 60);
      const yT = padT + ch * (1 - thresh / 100);
      let bars = "", pts = [], dots = "", xlabels = "";
      segs.forEach((s, i) => {
        const pCnt = safeNum(s.passed), skCnt = safeNum(s.skipped), pr = safeNum(s.pass_rate);
        const cx = padL + step * (i + 0.5);
        const hp = (pCnt / maxCnt) * ch, hs = (skCnt / maxCnt) * ch;
        const yr = padT + ch * (1 - pr / 100);
        pts.push(`${cx},${yr.toFixed(1)}`);
        const th = `${s.label}\n完成次数: ${pCnt} ｜ 跳过次数: ${skCnt}\n结局完成占比: ${pr}% (参考 CI ${fmtCi(s.ci95)})`;
        bars += `<g data-tip="${esc(th)}"><rect x="${cx - 15}" y="${padT + ch - hp}" width="13" height="${hp}" rx="3" fill="var(--success)" /><rect x="${cx + 2}" y="${padT + ch - hs}" width="13" height="${hs}" rx="3" fill="var(--error)" /></g>`;
        dots += `<circle cx="${cx}" cy="${yr}" r="4.5" fill="var(--warning)" stroke="var(--card)" stroke-width="1.5" data-tip="${esc(th)}" />`;
        dots += `<text x="${cx}" y="${Math.max(14, yr - 8)}" text-anchor="middle" fill="var(--warning)" font-size="12" font-weight="600">${esc(pr)}%</text>`;
        xlabels += `<text x="${cx}" y="${H - 14}" text-anchor="middle" fill="var(--foreground)" font-size="12">${esc(s.label)}</text>`;
      });
      tutEl.innerHTML = `<svg viewBox="0 0 ${W} ${H}" class="w-full h-auto min-w-[420px]">
        <line x1="${padL}" y1="${padT + ch}" x2="${W - padR}" y2="${padT + ch}" stroke="var(--border)" />
        <line x1="${padL}" y1="${yT}" x2="${W - padR}" y2="${yT}" stroke="var(--error)" stroke-dasharray="5,4" />
        <text x="${W - padR + 4}" y="${yT + 4}" fill="var(--error)" font-size="12">${esc(thresh)}%</text>
        ${bars}<polyline fill="none" stroke="var(--warning)" stroke-width="2.5" points="${pts.join(" ")}" />${dots}${xlabels}</svg>`;
      bindTip(tutEl.querySelector("svg"));
    }

    const settledCutoff = xcheck.settled_cutoff || null;
    const devSeries = (metrics.mini_device || {}).series || [];
    const retMap = Object.fromEntries(((metrics.mini_ret || {}).series || []).map(r => [r.timestamp, (r.values || {}).ret_new_active_device_rate_a1d]));
    const convMap = Object.fromEntries(((metrics.mini_conversion || {}).series || []).map(r => [r.timestamp, (r.values || {}).mini_app_start_rate]));
    const trendEl = document.getElementById("chart-trend");
    if (!devSeries.length) {
      trendEl.innerHTML = `<div class="text-xs text-[var(--muted-foreground)]">暂无宏观趋势数据</div>`;
    } else {
      const W = 540, H = 270, padL = 42, padR = 40, padT = 26, padB = 38;
      const cw = W - padL - padR, ch = H - padT - padB, step = cw / devSeries.length;
      const maxDau = Math.max(10, ...devSeries.map(r => safeNum((r.values || {}).active_device_num)));
      let bars = "", d1Pts = [], srPts = [], dots = "", xlabels = "";
      devSeries.forEach((r, i) => {
        const dt = String(r.timestamp || "");
        const dau = safeNum((r.values || {}).active_device_num), nu = safeNum((r.values || {}).new_active_device_num);
        const d1 = (retMap[dt] != null && (!settledCutoff || dt <= settledCutoff)) ? safeNum(retMap[dt]) : null;
        const sr = (convMap[dt] != null && (!meta.today_date || dt < meta.today_date)) ? safeNum(convMap[dt]) : null;
        const cx = padL + step * (i + 0.5);
        const hd = (dau / maxDau) * ch, hn = (nu / maxDau) * ch;
        const th = `${dt}\n活跃: ${dau} ｜ 新增: ${nu}\n次留: ${d1 !== null ? d1 + "%" : "未结算"}\n启动率: ${sr !== null ? sr + "%" : "未结算"}`;
        bars += `<g data-tip="${esc(th)}"><rect x="${cx - 13}" y="${padT + ch - hd}" width="12" height="${hd}" rx="3" fill="var(--chart-1)" /><rect x="${cx + 1}" y="${padT + ch - hn}" width="12" height="${hn}" rx="3" fill="var(--chart-2)" /></g>`;
        if (d1 !== null) { const y1 = padT + ch * (1 - d1 / 100); d1Pts.push(`${cx},${y1.toFixed(1)}`); dots += `<circle cx="${cx}" cy="${y1}" r="4" fill="var(--warning)" data-tip="${esc(th)}" />`; }
        if (sr !== null) { const ys = padT + ch * (1 - sr / 100); srPts.push(`${cx},${ys.toFixed(1)}`); dots += `<circle cx="${cx}" cy="${ys}" r="4" fill="var(--success)" data-tip="${esc(th)}" />`; }
        xlabels += `<text x="${cx}" y="${H - 12}" text-anchor="middle" fill="var(--foreground)" font-size="12">${esc(dt.slice(5))}</text>`;
      });
      trendEl.innerHTML = `<svg viewBox="0 0 ${W} ${H}" class="w-full h-auto min-w-[420px]">
        <line x1="${padL}" y1="${padT + ch}" x2="${W - padR}" y2="${padT + ch}" stroke="var(--border)" />
        ${bars}<polyline fill="none" stroke="var(--success)" stroke-width="2" points="${srPts.join(" ")}" /><polyline fill="none" stroke="var(--warning)" stroke-width="2" points="${d1Pts.join(" ")}" />${dots}${xlabels}</svg>`;
      bindTip(trendEl.querySelector("svg"));
    }

    if (!diag) {
      document.getElementById("diag-summary").innerHTML = `未附加 AI diagnosis.json，请先运行分析生成诊断。`;
      document.getElementById("diag-actions").innerHTML = "";
    } else {
      const verN = (refCheck.verified || []).length;
      const unvN = (refCheck.unverified || []).length;
      const refBadge = unvN > 0
        ? ` <span class="inline-block rounded-full border border-[var(--warning)]/40 text-[var(--warning)] bg-[var(--warning)]/10 px-2 py-0.5 text-xs font-semibold ml-1">代码引用: 已核验 ${safeNum(verN)} / 待核验 ${safeNum(unvN)} (${esc((refCheck.unverified || []).join(", "))})</span>`
        : ` <span class="inline-block rounded-full border border-[var(--success)]/40 text-[var(--success)] bg-[var(--success)]/10 px-2 py-0.5 text-xs font-semibold ml-1">代码引用: 已核验 ${safeNum(verN)}</span>`;
      document.getElementById("diag-summary").innerHTML = `<strong>核心结论：</strong>${esc(diag.summary || "")}${refBadge}`;
      document.getElementById("diag-actions").innerHTML = (diag.actions || []).map(a => {
        const cls = a.priority === "P0" ? "border-[var(--error)]/40 text-[var(--error)] bg-[var(--error)]/10" : "border-[var(--warning)]/40 text-[var(--warning)] bg-[var(--warning)]/10";
        return `<div class="rounded-xl border border-[var(--border)] bg-[var(--card)] p-4 space-y-1.5 text-xs">
          <span class="inline-block rounded-full border px-2 py-0.5 font-semibold ${cls}">${esc(a.priority || "P2")}</span>
          <h4 class="text-sm font-bold text-[var(--foreground)] pt-1">${esc(a.title || "")}</h4>
          <p class="text-[var(--muted-foreground)]"><strong class="text-[var(--foreground)]">数据证据：</strong>${esc(a.evidence || "")}</p>
          <p class="text-[var(--muted-foreground)]"><strong class="text-[var(--foreground)]">代码定位：</strong><code class="text-[var(--code-foreground)]">${esc(a.code_ref || "-")}</code></p>
          <p class="text-[var(--muted-foreground)]"><strong class="text-[var(--foreground)]">改法建议：</strong>${esc(a.fix || "")}</p>
          <p class="text-[var(--muted-foreground)]"><strong class="text-[var(--foreground)]">下版本验收：</strong>${esc(a.verify_metric || "")}</p>
        </div>`;
      }).join("");
    }

    const builds = tapdb.builds || [];
    const bDim = cv.build_dimension || "build_id";
    const bEvs = cv.build_compare_events || ["launch", "load_done"];
    document.getElementById("builds-table").innerHTML = !builds.length
      ? `<div class="text-xs text-[var(--muted-foreground)]">暂无 ${esc(bDim)} 数据</div>`
      : `<table class="w-full text-xs border-collapse"><thead><tr class="border-b border-[var(--border)] text-[var(--muted-foreground)]"><th class="py-2 px-2 text-left">${esc(bDim)}</th><th class="py-2 px-2 text-left">活跃窗口</th>${bEvs.map((e, i) => `<th class="py-2 px-2 text-right">${esc(e)}${i > 0 ? " (%)" : ""}</th>`).join("")}</tr></thead><tbody>${builds.map(b => {
          const span = b.first_seen_date ? `${esc(b.first_seen_date)}~${esc(b.last_seen_date || b.first_seen_date)}` : "-";
          return `<tr class="border-b border-[var(--border)]"><td class="py-2 px-2 font-mono">${esc(b.build_id)}</td><td class="py-2 px-2">${span}</td>${bEvs.map((e, i) => {
            const cnt = esc(safeNum(b[e], 0));
            const rVal = b[e + "_rate"];
            const rateTxt = i > 0 ? ` (${rVal != null ? esc(safeNum(rVal, 0)) : "-"}%)` : "";
            return `<td class="py-2 px-2 text-right tabular-nums">${cnt}${rateTxt}</td>`;
          }).join("")}</tr>`;
        }).join("")}</tbody></table>`;

    const reviews = taptap.reviews || [];
    function renderReviews(f) {
      const items = reviews.filter(r => { const s = safeNum(r.score, 0); return f === "low" ? s <= 2 : f === "mid" ? s === 3 : f === "high" ? s >= 4 : true; });
      document.getElementById("rev-list").innerHTML = !items.length
        ? `<div class="text-xs text-[var(--muted-foreground)]">该筛选下暂无评价</div>`
        : items.map(r => {
            const s = Math.max(0, Math.min(5, safeNum(r.score, 0)));
            const dt = fmtLocalDate(r.updated_time, tzName);
            const createdDt = fmtLocalDate(r.created_time, tzName);
            const timeLabel = (createdDt && dt && createdDt !== dt) ? `${createdDt} 发布 · ${dt} 修改` : dt;
            const link = safeUrl(r.url);
            return `<div class="rounded-lg border border-[var(--border)] bg-[var(--background)] p-3 text-xs space-y-1">
              <div class="flex flex-wrap justify-between gap-2 text-[var(--muted-foreground)]">
                <span><strong class="${s <= 2 ? "text-[var(--error)]" : "text-[var(--warning)]"}">${"★".repeat(Math.max(1, Math.round(s)))} (${esc(s)}★)</strong> · ${esc(r.author || "玩家")} · ${esc(r.device || "未知设备")} · 时长 ${esc(r.played_tips || "-")}</span>
                <span>${esc(timeLabel)} ${r.has_official_comment ? "· 已官方回复" : ""} ${link ? `· <a class="text-[var(--link)] underline" href="${link}" target="_blank" rel="noopener noreferrer">原文</a>` : ""}</span>
              </div>
              <div class="text-sm">${esc(r.contents || "")}</div>
            </div>`;
          }).join("");
    }
    renderReviews("all");

    document.getElementById("rev-filters").addEventListener("click", e => {
      const btn = e.target.closest("button[data-f]");
      if (!btn) return;
      document.querySelectorAll(".rev-btn").forEach(b => { b.className = "rev-btn rounded-lg border border-[var(--border)] bg-[var(--background)] text-[var(--muted-foreground)] px-2.5 py-1 text-xs font-semibold cursor-pointer"; });
      btn.className = "rev-btn rounded-lg border border-[var(--primary)] bg-[var(--primary)] text-[var(--primary-foreground)] px-2.5 py-1 text-xs font-semibold cursor-pointer";
      renderReviews(btn.dataset.f);
    });

    document.querySelectorAll(".tab-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        const target = btn.dataset.tab;
        document.querySelectorAll(".tab-btn").forEach(b => b.setAttribute("aria-selected", String(b === btn)));
        document.querySelectorAll("[data-panel]").forEach(p => p.classList.toggle("hidden", p.getAttribute("data-panel") !== target));
      });
    });
  })();
  </script>
</body>
</html>
"""

REF_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_./-])([A-Za-z0-9_./-]+\.(?:tsx|ts|jsx|js|mjs|cjs|py|cs|lua|json|yaml|yml|md))(?::(\d+)(?:-(\d+))?)?(?![A-Za-z0-9_./-])"
)


def json_for_script(obj: Any) -> str:
    return (
        json.dumps(obj, ensure_ascii=False, allow_nan=False)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
    )


def _single_pass_replace(template: str, mapping: dict[str, str]) -> str:
    pattern = re.compile("|".join(re.escape(k) for k in mapping))
    return pattern.sub(lambda m: mapping[m.group(0)], template)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        with tmp_path.open("w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def redact_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Return a sanitized copy suitable for external/public sharing."""
    snap = copy.deepcopy(snapshot)
    meta = snap.setdefault("meta", {})
    meta["redacted"] = True
    meta["game_name"] = "Redacted Game"
    meta["slug"] = "redacted"
    meta["code_context"] = {
        "repo_path": "",
        "ref": "",
        "ref_resolved": False,
        "commit": None,
        "commit_full": None,
        "verified_refs": [],
        "missing_refs": [],
        "ref_line_counts": {},
    }
    if isinstance(snap.get("errors"), list):
        snap["errors"] = [{"source": e.get("source"), "error": "[redacted]"} for e in snap["errors"]]
    for list_key in ("alerts", "all_triggered_alerts", "suppressed_alerts", "recovered_alerts"):
        if isinstance(snap.get(list_key), list):
            for item in snap[list_key]:
                if isinstance(item, dict):
                    if "evidence" in item:
                        item["evidence"] = "[redacted]"
                    if item.get("rule_id") == "recent_negative_reviews" and "title" in item:
                        item["title"] = "近期存在 1-2★ 差评（已脱敏）"
    tapdb = snap.get("tapdb")
    if isinstance(tapdb, dict) and "project_id" in tapdb:
        tapdb["project_id"] = 0
    taptap = snap.get("taptap_cli") or {}
    if isinstance(taptap, dict):
        if "dev_id" in taptap:
            taptap["dev_id"] = 0
        if "app_id" in taptap:
            taptap["app_id"] = 0
        for r in taptap.get("reviews") or []:
            r["review_id"] = None
            r["author"] = "[player]"
            r["device"] = "[redacted]"
            r["contents"] = "[redacted]"
            r["url"] = ""
    return snap


def redact_diagnosis(diagnosis: dict[str, Any] | None) -> dict[str, Any] | None:
    """Omit free-text AI diagnosis on public redacted exports to prevent free-text leakage."""
    return None


def verify_diagnosis_refs(diagnosis: dict[str, Any] | None, snapshot: dict[str, Any]) -> dict[str, Any]:
    """Strictly verify diagnosis code_ref file paths (and optional line bounds) against snapshot code_context."""
    if not diagnosis:
        return {"verified": [], "unverified": []}
    code_ctx = (snapshot.get("meta") or {}).get("code_context") or {}
    if "ref_resolved" in code_ctx and not code_ctx.get("ref_resolved"):
        all_paths = [
            m.group(0)
            for action in (diagnosis.get("actions") or [])
            for m in REF_PATTERN.finditer(str(action.get("code_ref") or ""))
        ]
        return {"verified": [], "unverified": sorted(set(all_paths))}

    verified_set = set(code_ctx.get("verified_refs") or [])
    line_counts = code_ctx.get("ref_line_counts") or {}
    verified, unverified = [], []
    for action in diagnosis.get("actions") or []:
        raw_ref = str(action.get("code_ref") or "")
        for m in REF_PATTERN.finditer(raw_ref):
            path_str, line_start, line_end = m.group(1), m.group(2), m.group(3)
            raw_tok = m.group(0)
            if path_str not in verified_set:
                unverified.append(raw_tok)
                continue
            if line_start and path_str in line_counts:
                max_ln = int(line_counts[path_str])
                s_ln = int(line_start)
                e_ln = int(line_end) if line_end else s_ln
                if s_ln < 1 or e_ln < s_ln or e_ln > max_ln:
                    unverified.append(raw_tok)
                    continue
            verified.append(path_str)
    return {"verified": sorted(set(verified)), "unverified": sorted(set(unverified))}


def qa_check(html_text: str, fmt: str) -> None:
    stripped = re.sub(r'<script id="dashboard-data" type="application/json">.*?</script>', "", html_text, flags=re.DOTALL)
    for token in ("__DASHBOARD_JSON__", "__ECHARTS_INLINE__", "__PAGE_TITLE__", "__SHARED_HELPERS__"):
        if token in stripped:
            raise RuntimeError(f"QA failed: unreplaced placeholder {token}")
    match = re.search(r'<script id="dashboard-data" type="application/json">(.*?)</script>', html_text, re.DOTALL)
    if not match:
        raise RuntimeError("QA failed: dashboard-data script tag missing")
    parsed = json.loads(match.group(1))
    if not isinstance(parsed, dict) or "snapshot" not in parsed:
        raise RuntimeError("QA failed: embedded dashboard JSON invalid")
    if fmt == "offline":
        if "echarts" not in html_text or len(html_text.encode("utf-8")) < 500_000:
            raise RuntimeError("QA failed: offline ECharts payload missing or incomplete")
    elif fmt == "artifact":
        if "tailwindcss.min.js" not in html_text:
            raise RuntimeError("QA failed: artifact missing allowlisted Tailwind script")
        if re.search(r":root\s*\{", html_text):
            raise RuntimeError("QA failed: artifact must not define :root color fallbacks")


def main() -> int:
    parser = argparse.ArgumentParser(description="Render interactive HTML analytics report.")
    parser.add_argument("--snapshot", required=True, help="Input snapshot JSON path")
    parser.add_argument("--diagnosis", default="", help="Optional AI diagnosis JSON path")
    parser.add_argument("--format", choices=["offline", "artifact"], default="offline")
    parser.add_argument("--redact", action="store_true", help="Strip IDs, reviews, alert evidence, Git context, and free-text diagnosis for public sharing")
    parser.add_argument("--out", required=True, help="Output HTML file path")
    args = parser.parse_args()

    snap_path = Path(args.snapshot).expanduser().resolve()
    snapshot = json.loads(snap_path.read_text(encoding="utf-8"))
    if args.redact:
        snapshot = redact_snapshot(snapshot)

    diagnosis = None
    if args.diagnosis:
        diag_path = Path(args.diagnosis).expanduser().resolve()
        if not diag_path.is_file():
            raise FileNotFoundError(f"Specified diagnosis file does not exist: {diag_path}")
        diagnosis = json.loads(diag_path.read_text(encoding="utf-8"))

    ref_check = verify_diagnosis_refs(diagnosis, snapshot)
    if args.redact:
        snapshot.setdefault("meta", {})["diagnosis_redacted"] = diagnosis is not None
        diagnosis = redact_diagnosis(diagnosis)
        ref_check = {"verified": [], "unverified": []}
    meta = snapshot.get("meta") or {}
    title = html.escape(f"{meta.get('game_name') or 'Game Analytics'} - 诊断报告 ({meta.get('end_date') or ''})")
    data_json = json_for_script({"snapshot": snapshot, "diagnosis": diagnosis, "ref_check": ref_check})

    if args.format == "offline":
        if not ECHARTS_PATH.exists():
            raise FileNotFoundError(f"Missing inlined ECharts vendor file: {ECHARTS_PATH}")
        echarts_js = ECHARTS_PATH.read_text(encoding="utf-8").replace("</script>", "<\\/script>")
        rendered = _single_pass_replace(
            OFFLINE_TEMPLATE,
            {
                "__PAGE_TITLE__": title,
                "__DASHBOARD_JSON__": data_json,
                "__ECHARTS_INLINE__": echarts_js,
                "__SHARED_HELPERS__": SHARED_JS_HELPERS,
            },
        )
    else:
        rendered = _single_pass_replace(
            ARTIFACT_TEMPLATE,
            {
                "__PAGE_TITLE__": title,
                "__DASHBOARD_JSON__": data_json,
                "__SHARED_HELPERS__": SHARED_JS_HELPERS,
            },
        )

    qa_check(rendered, args.format)
    out_path = Path(args.out).expanduser().resolve()
    _atomic_write_text(out_path, rendered)

    print(json.dumps({
        "ok": True,
        "format": args.format,
        "html_path": str(out_path),
        "size_bytes": out_path.stat().st_size,
        "has_diagnosis": diagnosis is not None,
        "ref_check": ref_check,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
