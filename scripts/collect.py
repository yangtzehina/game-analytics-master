#!/usr/bin/env python3
"""Collect TapDB + TapTap CLI telemetry snapshot and evaluate dual-track rules."""

from __future__ import annotations

import argparse
import ast
import contextlib
import fcntl
import json
import math
import os
import random
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

TZ_CST = timezone(timedelta(hours=8))
SKILL_DIR = Path(__file__).resolve().parent.parent
TAPDB_SCRIPT = Path.home() / ".agents" / "skills" / "tapdb-data-analysis" / "scripts" / "tapdb_query.py"
TAPDB_QUERY_PY = Path.home() / ".agents" / "skills" / "tapdb-data-analysis" / "scripts" / "tapdb" / "query.py"
DEFAULT_ENV_FILE = Path.home() / ".config" / "game-analytics-master" / "env"

SEVERITY_RANK = {"P0": 3, "P1": 2, "P2": 1}
INVALID_BUILD_IDS = {"", "(empty)", "empty", "null", "none", "unknown", "undefined", "-"}
RETRYABLE_HINTS = ("429", "rate limit", "too many requests", "timeout", "timed out", "502", "503", "504", "connection", "temporarily unavailable", "reset by peer", "eof")
NON_RETRYABLE_HINTS = ("invalid_cli_args", "unauthorized", "permission", "forbidden", "invalid parameter", "401", "403")

TIME_GROUP_DIM = {
    "columnType": "timestamp",
    "tableType": 0,
    "timeTypeColumnFormat": "day",
    "selectType": "datetime",
    "propType": "staid_prop",
    "columnDesc": "事件发生时间",
    "columnName": "time",
}

HOUR_GROUP_DIM = {
    "columnType": "timestamp",
    "tableType": 0,
    "timeTypeColumnFormat": "hour",
    "selectType": "datetime",
    "propType": "staid_prop",
    "columnDesc": "事件发生时间",
    "columnName": "time",
}


def resolve_tz(tz_name: str | None) -> tzinfo:
    name = (tz_name or "Asia/Shanghai").strip()
    try:
        return ZoneInfo(name)
    except Exception:
        return TZ_CST


def load_env_file(env_path: Path) -> None:
    """Load KEY=VALUE pairs from env_path if present without overriding existing env."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip("'\"")
        if key and key not in os.environ:
            os.environ[key] = val


def atomic_write_text(path: Path, text: str) -> None:
    """Write file atomically using same-directory temp file, fsync, and os.replace."""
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


@contextlib.contextmanager
def file_lock(lock_path: Path):
    """Advisory inter-process lock for read-modify-write alert state transitions."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def wilson_ci(successes: int | float | None, total: int | float | None, z: float = 1.96) -> tuple[float | None, float | None]:
    """Return 95% Wilson score confidence interval as (low_pct, high_pct), or (None, None) if invalid."""
    if successes is None or total is None:
        return (None, None)
    try:
        s = float(successes)
        n = float(total)
    except (TypeError, ValueError):
        return (None, None)
    if not (math.isfinite(s) and math.isfinite(n)) or n <= 0 or s < 0 or s > n:
        return (None, None)
    p = s / n
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    margin = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * n)) / n)) / denom
    return (round(max(0.0, (center - margin) * 100.0), 1), round(min(100.0, (center + margin) * 100.0), 1))


def to_num_strict(val: Any) -> float | None:
    """Parse finite number or return None on missing/invalid inputs."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    s = str(val).replace(",", "").strip()
    if not s or s.lower() in {"null", "none", "nan", "inf", "-inf", "-"}:
        return None
    try:
        f = float(s)
        return f if math.isfinite(f) else None
    except ValueError:
        return None


def to_int_strict(val: Any) -> int | None:
    f = to_num_strict(val)
    return int(round(f)) if f is not None else None


def to_num(val: Any, default: float = 0.0) -> float:
    f = to_num_strict(val)
    return f if f is not None else default


def to_int(val: Any, default: int = 0) -> int:
    i = to_int_strict(val)
    return i if i is not None else default


def _duration_to_ms(val: float | None, unit: str) -> float | None:
    if val is None:
        return None
    u = (unit or "ms").strip().lower()
    if u in {"s", "sec", "second", "seconds"}:
        return val * 1000.0
    if u in {"us", "microsecond", "microseconds"}:
        return val / 1000.0
    if u in {"m", "min", "minute", "minutes"}:
        return val * 60_000.0
    return val


def parse_json_output(raw: str) -> Any:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        for idx, ch in enumerate(text):
            if ch in "{[":
                try:
                    return json.loads(text[idx:])
                except json.JSONDecodeError:
                    continue
    return None


def _is_retryable_failure(rc: int, parsed: Any, err: str) -> bool:
    blob_parts = [err or ""]
    if isinstance(parsed, dict):
        if parsed.get("error") or ("return_code" in parsed and parsed.get("return_code") != 0):
            blob_parts.append(json.dumps(parsed, ensure_ascii=False))
        else:
            if rc == 0:
                return False
    blob = " ".join(blob_parts).lower()
    if any(tok in blob for tok in NON_RETRYABLE_HINTS):
        return False
    if rc != 0:
        return True
    if isinstance(parsed, dict) and (parsed.get("error") or ("return_code" in parsed and parsed.get("return_code") != 0)):
        return any(tok in blob for tok in RETRYABLE_HINTS)
    return parsed is None


def run_cmd(
    cmd: list[str],
    timeout: int = 135,
    retries: int = 3,
    backoff_base: float = 1.0,
) -> tuple[int, Any, str]:
    last_rc, last_data, last_err = 1, None, ""
    max_attempts = max(1, retries)
    for attempt in range(max_attempts):
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            parsed = parse_json_output(proc.stdout)
            err = (proc.stderr or "").strip()
            if parsed is None and proc.stdout.strip():
                err = (err + "\n" + proc.stdout.strip()[:400]).strip()
            last_rc, last_data, last_err = proc.returncode, parsed, err
            biz_err = isinstance(parsed, dict) and (
                bool(parsed.get("error")) or ("return_code" in parsed and parsed.get("return_code") != 0)
            )
            if proc.returncode == 0 and parsed is not None and not biz_err:
                return (last_rc, last_data, last_err)
            if not _is_retryable_failure(proc.returncode, parsed, err):
                return (last_rc, last_data, last_err)
        except Exception as exc:
            last_rc, last_data, last_err = 1, None, str(exc)
        if attempt + 1 < max_attempts and backoff_base > 0:
            delay = backoff_base * (2 ** attempt) + random.uniform(0.05, 0.35)
            time.sleep(delay)
    return (last_rc, last_data, last_err)


def check_tapdb_ua_patch(query_py: Path = TAPDB_QUERY_PY) -> bool:
    """Verify via AST that evtapi_post in tapdb-data-analysis sends a User-Agent header literal."""
    if not query_py.is_file():
        return False
    try:
        tree = ast.parse(query_py.read_text(encoding="utf-8", errors="ignore"))
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "evtapi_post":
            for child in ast.walk(node):
                if isinstance(child, ast.Constant) and isinstance(child.value, str):
                    if child.value.strip().lower() == "user-agent":
                        return True
    return False


def resolve_code_context(cfg: dict[str, Any]) -> dict[str, Any]:
    """Strictly verify configured code_refs against git repo ref and record full commit SHA + line counts."""
    repo_cfg = cfg.get("code_repo") or {}
    repo_path = str(repo_cfg.get("path") or "").strip()
    ref = str(repo_cfg.get("ref") or "HEAD").strip()
    refs = list(cfg.get("code_refs") or [])
    ctx: dict[str, Any] = {
        "repo_path": repo_path,
        "ref": ref,
        "ref_resolved": False,
        "commit": None,
        "commit_full": None,
        "verified_refs": [],
        "missing_refs": list(refs) if refs else [],
        "ref_line_counts": {},
    }
    if not repo_path or not Path(repo_path).exists():
        if refs:
            ctx["error"] = "code_repo.path missing or does not exist"
        return ctx

    try:
        rev = subprocess.run(["git", "-C", repo_path, "rev-parse", "--verify", f"{ref}^{{commit}}"], capture_output=True, text=True, timeout=10)
        if rev.returncode != 0:
            ctx["error"] = (rev.stderr or "").strip() or f"Failed to resolve git ref '{ref}'"
            return ctx
        full_sha = rev.stdout.strip()
        ctx["commit_full"] = full_sha
        ctx["commit"] = full_sha[:8]
        ctx["ref_resolved"] = True
    except Exception as exc:
        ctx["error"] = str(exc)
        return ctx

    verified: list[str] = []
    missing: list[str] = []
    line_counts: dict[str, int] = {}
    for rel in refs:
        rel_clean = str(rel).strip()
        if not rel_clean:
            continue
        try:
            chk = subprocess.run(["git", "-C", repo_path, "cat-file", "-e", f"{ctx['commit_full']}:{rel_clean}"], capture_output=True, timeout=10)
            if chk.returncode == 0:
                verified.append(rel_clean)
                show = subprocess.run(["git", "-C", repo_path, "show", f"{ctx['commit_full']}:{rel_clean}"], capture_output=True, text=True, timeout=10)
                if show.returncode == 0:
                    line_counts[rel_clean] = len(show.stdout.splitlines())
            else:
                missing.append(rel_clean)
        except Exception:
            missing.append(rel_clean)

    ctx["verified_refs"] = verified
    ctx["missing_refs"] = missing
    ctx["ref_line_counts"] = line_counts
    return ctx


class TapdbClient:
    """Serial wrapper over tapdb_query.py."""

    def __init__(self, region: str, project_id: int, errors: list[dict[str, str]], status_map: dict[str, str]):
        self.region = region
        self.project_id = str(project_id)
        self.errors = errors
        self.status_map = status_map

    def call(self, subcmd: str, extra_args: list[str], label: str) -> dict[str, Any] | None:
        cmd = [sys.executable, str(TAPDB_SCRIPT), subcmd, "-r", self.region, "-p", self.project_id, "--no-truncate"] + extra_args
        rc, data, err = run_cmd(cmd, timeout=135, retries=3)
        if rc != 0 or not isinstance(data, dict):
            self.errors.append({"source": f"tapdb.{label}", "error": err or f"exit={rc}"})
            self.status_map[f"tapdb.{label}"] = "error"
            return None
        if data.get("error"):
            self.errors.append({"source": f"tapdb.{label}", "error": str(data.get("message") or data)})
            self.status_map[f"tapdb.{label}"] = "error"
            return None
        if "return_code" in data and data.get("return_code") != 0:
            self.errors.append({"source": f"tapdb.{label}", "error": str(data.get("return_message") or data)})
            self.status_map[f"tapdb.{label}"] = "error"
            return None
        self.status_map[f"tapdb.{label}"] = "ok"
        return data

    def event_analysis(
        self,
        events: list[dict[str, Any]],
        start_date: str,
        end_date: str,
        group_by: list[dict[str, Any]] | None = None,
        label: str = "event_analysis",
        time_unit: str = "day",
    ) -> dict[str, Any] | None:
        if not events:
            return None
        has_time = bool(group_by and any(g.get("columnName") == "time" for g in group_by))
        if not group_by:
            group_by = [HOUR_GROUP_DIM if time_unit == "hour" else TIME_GROUP_DIM]
            has_time = True
        qp = {
            "events": events,
            "eventView": {
                "projectId": int(self.project_id),
                "startTime": start_date,
                "endTime": end_date,
                "timeParticleSize": time_unit if has_time else "total",
                "groupBy": group_by,
            },
        }
        return self.call("event_analysis", ["--qp", json.dumps(qp, ensure_ascii=False)], label)

    def funnel_analysis(
        self,
        events: list[dict[str, Any]],
        start_date: str,
        end_date: str,
        window_days: int = 1,
        label: str = "funnel",
    ) -> dict[str, Any] | None:
        if len(events) < 2:
            return None
        qp = {
            "events": [
                {
                    "eventId": ev["eventId"],
                    "eventName": ev["eventName"],
                    "eventDesc": ev.get("eventDesc") or ev["eventName"],
                    "type": 0,
                }
                for ev in events
            ],
            "eventView": {
                "projectId": int(self.project_id),
                "startTime": start_date,
                "endTime": end_date,
                "windowsPhaseSize": int(window_days),
                "windowsPhaseUnit": "day",
                "limitWindowsRange": False,
                "subject": "device",
                "groupBy": [],
            },
        }
        return self.call("event_analysis", ["--event-model", "funnel", "--qp", json.dumps(qp, ensure_ascii=False)], label)


def make_event_item(event_meta: dict[str, Any], analysis: str, analysis_desc: str, quota: str | None = None, quota_desc: str | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {
        "eventId": event_meta["eventId"],
        "eventName": event_meta["eventName"],
        "eventDesc": event_meta.get("eventDesc") or event_meta["eventName"],
        "analysis": analysis,
        "analysisDesc": analysis_desc,
        "type": 0,
    }
    if quota:
        item["quota"] = quota
        item["quotaDesc"] = quota_desc or quota
    return item


def make_prop_group(prop_meta: dict[str, Any]) -> dict[str, Any]:
    return {
        "columnName": prop_meta["columnName"],
        "columnDesc": prop_meta.get("columnDesc") or prop_meta["columnName"],
        "columnType": prop_meta["columnType"],
        "selectType": prop_meta["selectType"],
        "tableType": prop_meta.get("tableType", 0),
    }


def extract_ea_rows(resp: dict[str, Any] | None) -> tuple[list[str], list[list[Any]], list[Any]]:
    if not resp or not isinstance(resp.get("data"), dict):
        return ([], [], [])
    data = resp["data"]
    head = data.get("table_head") or []
    body = data.get("table_body") or {}
    return (head, body.get("values") or [], body.get("total_static") or [])


def _compact_active_rows(raw_data: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_data, list) or not raw_data:
        return []
    rows = raw_data if isinstance(raw_data[0], dict) else [dict(zip(raw_data[0], r)) for r in raw_data[1:]]
    out = []
    for r in rows:
        dt = str(r.get("date") or "").strip()[:10]
        if not dt:
            continue
        out.append({
            "date": dt,
            "dau": to_int_strict(r.get("dau")),
            "dau_new": to_int_strict(r.get("dau_new")),
            "wau": to_int_strict(r.get("wau")),
            "mau": to_int_strict(r.get("mau")),
        })
    out.sort(key=lambda x: x["date"])
    return out


def _compact_retention_rows(raw_data: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_data, list) or not raw_data:
        return []
    rows = raw_data if isinstance(raw_data[0], dict) else [dict(zip(raw_data[0], r)) for r in raw_data[1:]]
    out = []
    for r in rows:
        dt = str(r.get("activation_time_") or r.get("date") or "").strip()[:10]
        if not dt:
            continue
        compact: dict[str, Any] = {"date": dt, "newDevice": to_int_strict(r.get("newDevice"))}
        for k in ("DR1", "DR2", "DR3", "DR7", "DR14", "DR30", "DR1_rate", "DR2_rate", "DR3_rate", "DR7_rate", "DR14_rate", "DR30_rate"):
            if k in r and r.get(k) is not None:
                compact[k] = to_num_strict(r.get(k)) if k.endswith("_rate") else to_int_strict(r.get(k))
        out.append(compact)
    out.sort(key=lambda x: x["date"])
    return out


def collect_tapdb(
    cfg: dict[str, Any],
    start_date: str,
    end_date: str,
    today_date: str,
    mode: str,
    errors: list[dict[str, str]],
    status_map: dict[str, str],
    now_dt: datetime,
) -> dict[str, Any]:
    tcfg = cfg.get("tapdb") or {}
    mcfg = cfg.get("metrics") or {}
    project_id = int(tcfg.get("project_id") or 0)
    region = tcfg.get("region") or "cn"
    if not project_id:
        return {}

    client = TapdbClient(region, project_id, errors, status_map)
    funnel_win = int(tcfg.get("funnel_window_days") or 1)
    result: dict[str, Any] = {
        "project_id": project_id,
        "region": region,
        "funnel_methodology": f"ordered_cohort_{funnel_win}d_window",
        "segment_methodology": "settled_outcome_ratio_total_times",
        "bury_window": {},
        "bury_today": {},
        "active": [],
        "retention": [],
        "funnel": [],
        "funnel_contract": {},
        "sub_funnels": [],
        "daily_funnel": [],
        "hourly_launch": {},
        "hourly_launch_metric": (cfg.get("rules") or {}).get("hourly_drop_metric", "launch"),
        "hourly_launch_agg": "total_times",
        "segments": [],
        "skip_reasons": [],
        "end_reasons": [],
        "mode_fail_summary": {},
        "mode_fail_reasons": [],
        "milestones": [],
        "economy_breakdown": [],
        "ad_by_slot": [],
        "durations": {},
        "builds": [],
        "data_coverage": {},
    }

    # 1. Ingestion overview (window + today)
    bw = client.call("bury_point_overview", ["-s", start_date, "-e", end_date], "bury_window")
    if bw and isinstance(bw.get("data"), dict):
        result["bury_window"] = bw["data"]

    if mode == "alert":
        bt = client.call("bury_point_overview", ["-s", today_date, "-e", today_date], "bury_today")
        if bt and isinstance(bt.get("data"), dict):
            result["bury_today"] = bt["data"]

    # 2. Active & Retention (query at least 9 days prior to now_dt for 7 settled baseline days)
    act = client.call("active", ["-s", start_date, "-e", end_date, "--quota", "dau", "wau", "mau", "-g", "time", "--group-unit", "day"], "active")
    if act:
        result["active"] = _compact_active_rows(act.get("data"))

    ret_start = min(start_date, (now_dt - timedelta(days=9)).strftime("%Y-%m-%d"))
    ret = client.call("retention", ["-s", ret_start, "-e", end_date, "-g", "activation_time", "--group-unit", "day"], "retention")
    if ret:
        result["retention"] = _compact_retention_rows(ret.get("data"))

    # 3. Event & Property Metadata
    ev_resp = client.call("list_events", ["--flat"], "list_events")
    ev_map: dict[str, dict[str, Any]] = {}
    if ev_resp and isinstance(ev_resp.get("data"), list):
        for ev in ev_resp["data"]:
            name = ev.get("eventName")
            if name and not ev.get("isDerivative") and ev.get("eventId"):
                ev_map[name] = ev

    prop_resp = client.call("list_props", ["--table-type", "0"], "list_props")
    prop_map: dict[str, dict[str, Any]] = {}
    if prop_resp and isinstance(prop_resp.get("data"), list):
        for pr in prop_resp["data"]:
            cname = pr.get("columnName")
            if cname:
                prop_map[cname] = pr

    labels = tcfg.get("labels") or {}
    ev_labels = labels.get("events") or {}

    # 4. True Ordered Funnel (--event-model funnel) + strict contract verification
    def _parse_funnel(ev_names: list[str], lbl: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        requested = [str(n) for n in ev_names if str(n).strip()]
        contract: dict[str, Any] = {
            "status": "skipped",
            "requested_events": requested,
            "resolved_events": [],
            "missing_events": [],
        }
        if not requested:
            return ([], [], contract)
        missing = [n for n in requested if n not in ev_map]
        resolved = [n for n in requested if n in ev_map]
        contract["resolved_events"] = resolved
        contract["missing_events"] = missing
        if missing:
            err_msg = f"missing required funnel events: {', '.join(missing)}"
            errors.append({"source": f"tapdb.{lbl}", "error": err_msg})
            status_map[f"tapdb.{lbl}"] = "error"
            contract["status"] = "error"
            contract["error"] = err_msg
            return ([], [], contract)
        if len(requested) < 2:
            contract["status"] = "error"
            contract["error"] = "funnel requires at least 2 events"
            return ([], [], contract)

        f_resp = client.funnel_analysis([ev_map[n] for n in requested], start_date, end_date, funnel_win, lbl)
        if f_resp is None:
            contract["status"] = "error"
            contract["error"] = "funnel API call failed"
            return ([], [], contract)

        fdata = f_resp.get("data") or {}
        y_list = fdata.get("y") or []
        total_node = (y_list[0].get("总计") if y_list and isinstance(y_list[0], dict) else None) or {}
        steps = total_node.get("step") or []
        step_dates = total_node.get("step_date") or []
        x_dates = fdata.get("x") or []
        if len(steps) != len(requested):
            err_msg = f"funnel step length mismatch: expected {len(requested)}, got {len(steps)}"
            errors.append({"source": f"tapdb.{lbl}", "error": err_msg})
            status_map[f"tapdb.{lbl}"] = "error"
            contract["status"] = "error"
            contract["error"] = err_msg
            return ([], [], contract)

        raw_counts = [to_int_strict(v) for v in steps]
        if any(c is None or c < 0 for c in raw_counts):
            err_msg = f"invalid negative or non-numeric funnel step count: {steps}"
            errors.append({"source": f"tapdb.{lbl}", "error": err_msg})
            status_map[f"tapdb.{lbl}"] = "error"
            contract["status"] = "error"
            contract["error"] = err_msg
            return ([], [], contract)

        counts = [int(c) for c in raw_counts]  # type: ignore[arg-type]
        non_monotonic = any(counts[i] > counts[i - 1] for i in range(1, len(counts)))
        first_total = counts[0]
        prev_total: int | None = first_total
        parsed_steps: list[dict[str, Any]] = []
        for idx, ename in enumerate(requested):
            cnt = counts[idx]
            rate_top = (cnt * 100.0 / first_total) if first_total > 0 else None
            pct_top = round(rate_top, 1) if rate_top is not None else None
            if idx == 0:
                rate_prev = 100.0 if first_total > 0 else None
                pct_prev = 100.0 if first_total > 0 else None
                ci_prev_l, ci_prev_h = (None, None)
            elif prev_total is not None and prev_total > 0:
                rate_prev = cnt * 100.0 / prev_total
                pct_prev = round(rate_prev, 1)
                ci_prev_l, ci_prev_h = wilson_ci(cnt, prev_total)
            else:
                rate_prev = None
                pct_prev = None
                ci_prev_l, ci_prev_h = (None, None)
            ci_top_l, ci_top_h = wilson_ci(cnt, first_total)
            parsed_steps.append({
                "event": ename,
                "label": ev_labels.get(ename) or ev_map[ename].get("eventDesc") or ename,
                "devices": cnt,
                "rate_of_top": rate_top,
                "pct_of_top": pct_top,
                "rate_of_prev": rate_prev,
                "pct_of_prev": pct_prev,
                "ci95_of_top": [ci_top_l, ci_top_h],
                "ci95_of_prev": [ci_prev_l, ci_prev_h],
            })
            prev_total = cnt

        parsed_daily: list[dict[str, Any]] = []
        for d_idx, dt in enumerate(x_dates):
            if d_idx < len(step_dates):
                row_vals = step_dates[d_idx]
                if not isinstance(row_vals, list) or len(row_vals) != len(requested):
                    continue
                drec: dict[str, Any] = {"date": str(dt)[:10]}
                for s_idx, ename in enumerate(requested):
                    drec[ename] = to_int_strict(row_vals[s_idx])
                parsed_daily.append(drec)
        parsed_daily.sort(key=lambda r: r["date"])
        contract["status"] = "warning_non_monotonic" if non_monotonic else "ok"
        return (parsed_steps, parsed_daily, contract)

    main_steps, main_daily, main_contract = _parse_funnel(tcfg.get("funnel_events") or [], "funnel")
    result["funnel"] = main_steps
    result["daily_funnel"] = main_daily
    result["funnel_contract"] = main_contract
    for sf in tcfg.get("sub_funnels") or []:
        sf_id = sf.get("id", "sub")
        sf_steps, _, sf_contract = _parse_funnel(sf.get("events") or [], f"sub_funnel_{sf_id}")
        result["sub_funnels"].append({
            "id": sf_id,
            "title": sf.get("title") or "子漏斗",
            "contract": sf_contract,
            "steps": sf_steps,
        })

    # 4b. Hourly breakdown using additive total_times over sufficient prior days (in alert mode)
    drop_metric = (cfg.get("rules") or {}).get("hourly_drop_metric", "launch")
    if mode == "alert":
        if drop_metric not in ev_map:
            status_map["tapdb.hourly_launch"] = "error"
            errors.append({"source": "tapdb.hourly_launch", "error": f"hourly_drop_metric '{drop_metric}' missing in TapDB metadata"})
        else:
            min_prior = int((cfg.get("rules") or {}).get("today_login_drop_min_prior_days", 2))
            hourly_start = min(start_date, (now_dt - timedelta(days=max(7, min_prior + 2))).strftime("%Y-%m-%d"))
            h_resp = client.event_analysis(
                [make_event_item(ev_map[drop_metric], "total_times", "总次数")],
                hourly_start,
                today_date,
                [HOUR_GROUP_DIM],
                "hourly_launch",
                time_unit="hour",
            )
            _, h_values, _ = extract_ea_rows(h_resp)
            by_date: dict[str, dict[int, int]] = {}
            for row in h_values:
                ts = str(row[0] or "")
                val = to_int_strict(row[1])
                if len(ts) >= 13 and val is not None:
                    dt = ts[:10]
                    try:
                        hr = int(ts[11:13])
                    except ValueError:
                        continue
                    by_date.setdefault(dt, {})[hr] = val
            result["hourly_launch"] = by_date

    # 5. Config-driven segment/tutorial settled outcome ratio (total_times + unique device guard)
    scfg = tcfg.get("segment_analysis") or {}
    pass_ev = scfg.get("pass_event")
    skip_ev = scfg.get("skip_event")
    dim_prop = scfg.get("dim_prop")
    if pass_ev and skip_ev and dim_prop:
        if pass_ev not in ev_map or skip_ev not in ev_map or dim_prop not in prop_map:
            status_map["tapdb.segments"] = "error"
            errors.append({"source": "tapdb.segments", "error": "segment_analysis metadata missing"})
        else:
            items = [
                make_event_item(ev_map[pass_ev], "total_times", "总次数"),
                make_event_item(ev_map[skip_ev], "total_times", "总次数"),
                make_event_item(ev_map[pass_ev], "trig_device_num", "触发设备数"),
                make_event_item(ev_map[skip_ev], "trig_device_num", "触发设备数"),
            ]
            s_resp = client.event_analysis(items, start_date, end_date, [make_prop_group(prop_map[dim_prop])], "segments")
            _, values, _ = extract_ea_rows(s_resp)
            seg_labels = labels.get("segment_dim") or {}
            rows = []
            for row in values:
                seg_id = str(row[0])
                passed = to_int_strict(row[1]) if len(row) > 1 else None
                skipped = to_int_strict(row[2]) if len(row) > 2 else None
                pass_dev = to_int_strict(row[3]) if len(row) > 3 else None
                skip_dev = to_int_strict(row[4]) if len(row) > 4 else None
                if passed is None or skipped is None:
                    continue
                total = passed + skipped
                dev_lb = max(pass_dev or 0, skip_dev or 0) if (pass_dev is not None or skip_dev is not None) else None
                raw_rate = (passed * 100.0 / total) if total > 0 else None
                rate = round(raw_rate, 1) if raw_rate is not None else None
                ci_low, ci_high = wilson_ci(passed, total)
                rows.append({
                    "seg": int(seg_id) if seg_id.lstrip("-").isdigit() else seg_id,
                    "label": seg_labels.get(seg_id, f"Seg {seg_id}"),
                    "passed": passed,
                    "skipped": skipped,
                    "total": total,
                    "pass_devices": pass_dev,
                    "skip_devices": skip_dev,
                    "devices": dev_lb,
                    "attempts_per_device": round(total / dev_lb, 2) if dev_lb and dev_lb > 0 else None,
                    "pass_rate_raw": raw_rate,
                    "pass_rate": rate,
                    "ci95": [ci_low, ci_high],
                    "ci_basis": "event_level_reference",
                })
            rows.sort(key=lambda r: (0, r["seg"]) if isinstance(r["seg"], int) else (1, str(r["seg"])))
            result["segments"] = rows

    skip_reason_prop = scfg.get("skip_reason_prop")
    if skip_ev in ev_map and skip_reason_prop in prop_map:
        items = [make_event_item(ev_map[skip_ev], "total_times", "总次数")]
        sb_resp = client.event_analysis(items, start_date, end_date, [make_prop_group(prop_map[skip_reason_prop])], "skip_reasons")
        _, values, _ = extract_ea_rows(sb_resp)
        sb_labels = labels.get("skip_reason") or {}
        for row in values:
            k = str(row[0])
            result["skip_reasons"].append({"key": k, "label": sb_labels.get(k, k), "count": to_int(row[1])})

    end_ev = scfg.get("end_event")
    end_prop = scfg.get("end_reason_prop")
    if end_ev in ev_map and end_prop in prop_map:
        items = [make_event_item(ev_map[end_ev], "trig_device_num", "触发设备数")]
        te_resp = client.event_analysis(items, start_date, end_date, [make_prop_group(prop_map[end_prop])], "end_reasons")
        _, values, _ = extract_ea_rows(te_resp)
        te_labels = labels.get("end_reason") or {}
        for row in values:
            k = str(row[0])
            result["end_reasons"].append({"key": k, "label": te_labels.get(k, k), "devices": to_int(row[1])})

    # 6. Config-driven mode fail summary & reasons (with device lower bound)
    mfail_cfg = tcfg.get("mode_fail_analysis") or {}
    done_ev = mfail_cfg.get("done_event")
    fail_ev = mfail_cfg.get("fail_event")
    reason_prop = mfail_cfg.get("reason_prop")
    if done_ev and fail_ev:
        if done_ev not in ev_map or fail_ev not in ev_map:
            status_map["tapdb.mode_fail"] = "error"
            errors.append({"source": "tapdb.mode_fail", "error": "mode_fail_analysis events missing in metadata"})
        else:
            items = [
                make_event_item(ev_map[done_ev], "total_times", "总次数"),
                make_event_item(ev_map[fail_ev], "total_times", "总次数"),
                make_event_item(ev_map[done_ev], "trig_device_num", "触发设备数"),
                make_event_item(ev_map[fail_ev], "trig_device_num", "触发设备数"),
            ]
            d_resp = client.event_analysis(items, start_date, end_date, [TIME_GROUP_DIM], "mode_fail_summary")
            _, _, totals = extract_ea_rows(d_resp)
            if totals:
                done_cnt = to_int_strict(totals[1]) if len(totals) > 1 else None
                fail_cnt = to_int_strict(totals[2]) if len(totals) > 2 else None
                done_dev = to_int_strict(totals[3]) if len(totals) > 3 else None
                fail_dev = to_int_strict(totals[4]) if len(totals) > 4 else None
                if done_cnt is not None and fail_cnt is not None:
                    tot = done_cnt + fail_cnt
                    dev_lb = max(done_dev or 0, fail_dev or 0) if (done_dev is not None or fail_dev is not None) else None
                    raw_fail_rate = (fail_cnt * 100.0 / tot) if tot > 0 else None
                    ci_low, ci_high = wilson_ci(fail_cnt, tot)
                    result["mode_fail_summary"] = {
                        "title": mfail_cfg.get("title") or fail_ev,
                        "done": done_cnt,
                        "fail": fail_cnt,
                        "total": tot,
                        "done_devices": done_dev,
                        "fail_devices": fail_dev,
                        "devices": dev_lb,
                        "attempts_per_device": round(tot / dev_lb, 2) if dev_lb and dev_lb > 0 else None,
                        "fail_rate_raw": raw_fail_rate,
                        "fail_rate": round(raw_fail_rate, 1) if raw_fail_rate is not None else None,
                        "fail_ci95": [ci_low, ci_high],
                        "ci_basis": "event_level_reference",
                    }

    if fail_ev in ev_map and reason_prop in prop_map:
        items = [
            make_event_item(ev_map[fail_ev], "total_times", "总次数"),
            make_event_item(ev_map[fail_ev], "trig_device_num", "触发设备数"),
        ]
        df_resp = client.event_analysis(items, start_date, end_date, [make_prop_group(prop_map[reason_prop])], "mode_fail_reasons")
        _, values, _ = extract_ea_rows(df_resp)
        df_labels = labels.get("mode_fail_reason") or {}
        for row in values:
            k = str(row[0])
            result["mode_fail_reasons"].append({
                "key": k,
                "label": df_labels.get(k, f"{reason_prop}={k}"),
                "count": to_int(row[1]),
                "devices": to_int(row[2]) if len(row) > 2 else 0,
            })
        result["mode_fail_reasons"].sort(key=lambda r: -r["count"])

    # 7. Config-driven milestones, economy, ad
    ms_cfg = tcfg.get("milestone_analysis") or {}
    ms_ev, ms_prop = ms_cfg.get("event"), ms_cfg.get("prop")
    if ms_ev in ev_map and ms_prop in prop_map:
        items = [make_event_item(ev_map[ms_ev], "trig_device_num", "触发设备数")]
        r_resp = client.event_analysis(items, start_date, end_date, [make_prop_group(prop_map[ms_prop])], "milestones")
        _, values, _ = extract_ea_rows(r_resp)
        rows = [{"value": to_int(row[0]), "devices": to_int(row[1])} for row in values]
        rows.sort(key=lambda r: r["value"])
        result["milestones"] = rows

    ec_cfg = tcfg.get("economy_analysis") or {}
    ec_ev, ec_prop = ec_cfg.get("event"), ec_cfg.get("prop")
    if ec_ev in ev_map and ec_prop in prop_map:
        items = [
            make_event_item(ev_map[ec_ev], "total_times", "总次数"),
            make_event_item(ev_map[ec_ev], "trig_device_num", "触发设备数"),
        ]
        b_resp = client.event_analysis(items, start_date, end_date, [make_prop_group(prop_map[ec_prop])], "economy")
        _, values, _ = extract_ea_rows(b_resp)
        ec_labels = labels.get("economy_kind") or {}
        for row in values:
            k = str(row[0])
            result["economy_breakdown"].append({
                "kind": k,
                "label": ec_labels.get(k, k),
                "count": to_int(row[1]),
                "devices": to_int(row[2]) if len(row) > 2 else 0,
            })

    ad_cfg = tcfg.get("ad_analysis") or {}
    ad_ev, ad_prop = ad_cfg.get("event"), ad_cfg.get("prop")
    if ad_ev in ev_map and ad_prop in prop_map:
        items = [
            make_event_item(ev_map[ad_ev], "total_times", "总次数"),
            make_event_item(ev_map[ad_ev], "trig_device_num", "触发设备数"),
        ]
        a_resp = client.event_analysis(items, start_date, end_date, [make_prop_group(prop_map[ad_prop])], "ad_by_slot")
        _, values, _ = extract_ea_rows(a_resp)
        for row in values:
            result["ad_by_slot"].append({
                "ad_slot": str(row[0]),
                "count": to_int(row[1]),
                "devices": to_int(row[2]) if len(row) > 2 else 0,
            })

    # 8. Config-driven duration metrics (supports metrics.load/session + custom units + sample count)
    dur_specs = list(tcfg.get("duration_metrics") or [])
    load_metric_cfg = mcfg.get("load") or {}
    if load_metric_cfg.get("event") and not any(d.get("event") == load_metric_cfg.get("event") for d in dur_specs):
        dur_specs.insert(0, load_metric_cfg)
    sess_metric_cfg = mcfg.get("session") or {}
    if sess_metric_cfg.get("event") and not any(d.get("event") == sess_metric_cfg.get("event") for d in dur_specs):
        dur_specs.append(sess_metric_cfg)

    for dspec in dur_specs:
        ename, qname = dspec.get("event"), dspec.get("prop")
        if ename and qname and ename in ev_map and qname in prop_map:
            unit = str(dspec.get("unit") or qname)
            qdesc = prop_map[qname].get("columnDesc") or qname
            items = [
                make_event_item(ev_map[ename], "trig_device_num", "触发设备数"),
                make_event_item(ev_map[ename], "total_times", "总次数"),
                make_event_item(ev_map[ename], "median", "中位数", qname, qdesc),
                make_event_item(ev_map[ename], "avg", "均值", qname, qdesc),
                make_event_item(ev_map[ename], "min", "最小值", qname, qdesc),
                make_event_item(ev_map[ename], "max", "最大值", qname, qdesc),
            ]
            dur_resp = client.event_analysis(items, start_date, end_date, [TIME_GROUP_DIM], f"duration_{ename}")
            _, _, totals = extract_ea_rows(dur_resp)
            if totals:
                devs = to_int_strict(totals[1]) if len(totals) > 1 else None
                samples = to_int_strict(totals[2]) if len(totals) > 2 else None
                med_raw = to_num_strict(totals[3]) if len(totals) > 3 else None
                avg_raw = to_num_strict(totals[4]) if len(totals) > 4 else None
                min_raw = to_num_strict(totals[5]) if len(totals) > 5 else None
                max_raw = to_num_strict(totals[6]) if len(totals) > 6 else None
                med_ms = _duration_to_ms(med_raw, unit)
                avg_ms = _duration_to_ms(avg_raw, unit)
                result["durations"][ename] = {
                    "label": dspec.get("label") or ename,
                    "prop": qname,
                    "unit": unit,
                    "devices": devs,
                    "samples": samples,
                    "median": round(med_raw, 1) if med_raw is not None else None,
                    "avg": round(avg_raw, 1) if avg_raw is not None else None,
                    "min": round(min_raw, 1) if min_raw is not None else None,
                    "max": round(max_raw, 1) if max_raw is not None else None,
                    "median_ms": round(med_ms, 1) if med_ms is not None else None,
                    "avg_ms": round(avg_ms, 1) if avg_ms is not None else None,
                }

    # 9. Config-driven build comparison (with recency metadata, never sorted by traffic volume)
    build_dim = str(mcfg.get("build_dimension") or tcfg.get("build_dimension") or "build_id")
    build_events = [n for n in (tcfg.get("build_compare_events") or []) if n in ev_map]
    if build_events and build_dim in prop_map:
        items = [make_event_item(ev_map[n], "trig_device_num", "触发设备数") for n in build_events]
        bld_resp = client.event_analysis(items, start_date, end_date, [make_prop_group(prop_map[build_dim])], "builds")
        _, values, _ = extract_ea_rows(bld_resp)
        top_ev = build_events[0]

        # Fetch per-build active dates so recency is inferred from dates, never traffic volume
        build_dates: dict[str, list[str]] = {}
        bdate_resp = client.event_analysis(
            [make_event_item(ev_map[top_ev], "trig_device_num", "触发设备数")],
            start_date,
            end_date,
            [make_prop_group(prop_map[build_dim]), TIME_GROUP_DIM],
            "build_dates",
        )
        _, bd_values, _ = extract_ea_rows(bdate_resp)
        for row in bd_values:
            if len(row) >= 3:
                bid = str(row[0] or "").strip()
                dt = str(row[1] or "").strip()[:10]
                cnt = to_int_strict(row[2]) or 0
                if bid.lower() not in INVALID_BUILD_IDS and len(dt) == 10 and cnt > 0:
                    build_dates.setdefault(bid, []).append(dt)

        for row in values:
            bid = str(row[0] or "").strip()
            if bid.lower() in INVALID_BUILD_IDS:
                continue
            rec: dict[str, Any] = {"build_id": bid}
            for idx, ename in enumerate(build_events):
                rec[ename] = to_int_strict(row[idx + 1]) if len(row) > idx + 1 else None
            lcnt = rec.get(top_ev)
            for ename in build_events[1:]:
                ecnt = rec.get(ename)
                raw_rate = (ecnt * 100.0 / lcnt) if (lcnt is not None and lcnt > 0 and ecnt is not None) else None
                rec[f"{ename}_rate_raw"] = raw_rate
                rec[f"{ename}_rate"] = round(raw_rate, 1) if raw_rate is not None else None
            dts = sorted(set(build_dates.get(bid, [])))
            rec["first_seen_date"] = dts[0] if dts else None
            rec["last_seen_date"] = dts[-1] if dts else None
            result["builds"].append(rec)

        result["builds"].sort(
            key=lambda r: (r.get("last_seen_date") or "", r.get("first_seen_date") or "", r.get(top_ev) or 0),
            reverse=True,
        )

    # 10. Data coverage summary (guards against treating partial custom tracking rollout as full 7d history)
    win_detail = {row.get("eventName"): row for row in (result.get("bury_window") or {}).get("detail") or []}
    top_funnel_ev = (tcfg.get("funnel_events") or ["launch"])[0]
    launch_recv = to_int_strict((win_detail.get(top_funnel_ev) or {}).get("receive"))
    dev_login_recv = to_int_strict((win_detail.get("device_login") or {}).get("receive"))
    tracking_start = str(tcfg.get("tracking_start_date") or "").strip() or None
    funnel_active_days = sum(1 for r in main_daily if (r.get(top_funnel_ev) or 0) > 0)
    active_days = len(result["active"])
    partial_cov = bool(
        (tracking_start and tracking_start > start_date)
        or (active_days >= 2 and 0 < funnel_active_days < active_days)
    )
    result["data_coverage"] = {
        "tracking_start_date": tracking_start,
        "window_days": active_days,
        "funnel_active_days": funnel_active_days,
        "top_event": top_funnel_ev,
        "top_event_receive": launch_recv,
        "device_login_receive": dev_login_recv,
        "partial_tracking_coverage": partial_cov,
    }

    return result


def collect_taptap_cli(
    cfg: dict[str, Any],
    start_date: str,
    end_date: str,
    errors: list[dict[str, str]],
    status_map: dict[str, str],
    now_dt: datetime,
) -> dict[str, Any]:
    tcfg = cfg.get("taptap_cli") or {}
    dev_id = int(tcfg.get("dev_id") or 0)
    app_id = int(tcfg.get("app_id") or 0)
    if not dev_id or not app_id:
        return {}

    ret_start = min(start_date, (now_dt - timedelta(days=9)).strftime("%Y-%m-%d"))
    out: dict[str, Any] = {
        "dev_id": dev_id,
        "app_id": app_id,
        "metrics": {},
        "ret_new_devices_by_date": {},
        "reviews": [],
    }
    for metric in ["mini_device", "mini_ret", "mini_conversion", "mini_duration"]:
        q_start = ret_start if metric in {"mini_device", "mini_ret"} else start_date
        payload = json.dumps({"metric": metric, "start_date": q_start, "end_date": end_date})
        rc, data, err = run_cmd(
            ["taptap-cli", "dashboard-stats", "get", "--dev-id", str(dev_id), "--app-id", str(app_id), "--data", payload],
            retries=3,
        )
        if rc != 0 or not isinstance(data, dict) or not data.get("ok"):
            errors.append({"source": f"taptap-cli.{metric}", "error": err or str(data)})
            status_map[f"taptap.{metric}"] = "error"
            continue
        status_map[f"taptap.{metric}"] = "ok"
        res = (data.get("data") or {}).get("result") or {}
        series = res.get("series") or []
        if metric == "mini_device":
            out["ret_new_devices_by_date"] = {
                str(r.get("timestamp")): to_int_strict((r.get("values") or {}).get("new_active_device_num"))
                for r in series
                if r.get("timestamp")
            }
            series = [r for r in series if str(r.get("timestamp") or "") >= start_date]
        out["metrics"][metric] = {
            "highlights": res.get("highlights") or [],
            "series": series,
            "summary": (res.get("summary") or {}).get("values") or {},
        }

    # Paginate reviews until cutoff window (distinguishing created_time vs updated_time)
    page_size = int(tcfg.get("reviews_page_size") or 20)
    max_pages = max(1, int(tcfg.get("reviews_max_pages") or 3))
    neg_hours = int((cfg.get("rules") or {}).get("negative_review_hours", 48))
    review_cutoff = now_dt.timestamp() - neg_hours * 3600
    seen_ids: set[Any] = set()
    for page in range(1, max_pages + 1):
        rev_payload = json.dumps({"page": page, "page_size": page_size, "order": "update"})
        rc, data, err = run_cmd(
            ["taptap-cli", "player-feedback", "list-player-reviews", "--dev-id", str(dev_id), "--app-id", str(app_id), "--data", rev_payload],
            retries=3,
        )
        if rc != 0 or not isinstance(data, dict) or not data.get("ok"):
            errors.append({"source": "taptap-cli.reviews", "error": err or str(data)})
            status_map["taptap.reviews"] = "error"
            break
        status_map["taptap.reviews"] = "ok"
        raw_list = ((data.get("data") or {}).get("result") or {}).get("list") or []
        if not raw_list:
            break
        oldest_ts = None
        for r in raw_list:
            rid = r.get("review_id")
            if rid is not None and rid in seen_ids:
                continue
            if rid is not None:
                seen_ids.add(rid)
            uts = int(r.get("updated_time") or 0)
            oldest_ts = uts if oldest_ts is None else min(oldest_ts, uts)
            out["reviews"].append({
                "review_id": rid,
                "score": r.get("score"),
                "contents": (r.get("contents") or "").strip(),
                "device": r.get("device") or "",
                "played_tips": r.get("played_tips") or "",
                "author": (r.get("author") or {}).get("name") or "",
                "created_time": r.get("created_time") or 0,
                "updated_time": uts,
                "has_official_comment": bool(r.get("has_official_comment")),
                "url": r.get("url") or "",
            })
        if len(raw_list) < page_size or (oldest_ts is not None and oldest_ts < review_cutoff):
            break

    return out


def compute_retention_crosscheck(
    tapdb: dict[str, Any],
    taptap: dict[str, Any],
    min_new_dev: int,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """Compare settled TapTap mini_ret D1 vs TapDB retention DR1_rate without discarding genuine 0% or masking missing denominators."""
    settled_cutoff = (now_dt - timedelta(days=2)).strftime("%Y-%m-%d") if now_dt else "9999-12-31"
    mini_ret_series = ((taptap.get("metrics") or {}).get("mini_ret") or {}).get("series") or []
    mini_dev_series = ((taptap.get("metrics") or {}).get("mini_device") or {}).get("series") or []
    new_dev_by_date: dict[str, int | None] = {}
    for r in mini_dev_series:
        dt = r.get("timestamp")
        if dt:
            new_dev_by_date[str(dt)] = to_int_strict((r.get("values") or {}).get("new_active_device_num"))
    for dt, val in (taptap.get("ret_new_devices_by_date") or {}).items():
        if dt not in new_dev_by_date or new_dev_by_date[dt] is None:
            new_dev_by_date[str(dt)] = to_int_strict(val)

    taptap_settled: list[tuple[str, float, int]] = []
    tt_saw_unknown_denom = False
    tt_saw_insufficient = False
    for r in sorted(mini_ret_series, key=lambda x: str(x.get("timestamp") or "")):
        dt = str(r.get("timestamp") or "").strip()[:10]
        raw_val = (r.get("values") or {}).get("ret_new_active_device_rate_a1d")
        val = to_num_strict(raw_val)
        if not dt or dt > settled_cutoff or val is None:
            continue
        nd = new_dev_by_date.get(dt)
        if nd is None:
            tt_saw_unknown_denom = True
            continue
        if nd < min_new_dev:
            tt_saw_insufficient = True
            continue
        taptap_settled.append((dt, round(val, 2), nd))

    tapdb_settled: list[tuple[str, float, int]] = []
    tb_saw_unknown_denom = False
    tb_saw_insufficient = False
    for r in sorted(tapdb.get("retention") or [], key=lambda x: str(x.get("date") or "")):
        dt = str(r.get("date") or "").strip()[:10]
        rate = to_num_strict(r.get("DR1_rate"))
        nd = to_int_strict(r.get("newDevice"))
        if not dt or dt > settled_cutoff or rate is None:
            continue
        if nd is None:
            tb_saw_unknown_denom = True
            continue
        if nd < min_new_dev:
            tb_saw_insufficient = True
            continue
        tapdb_settled.append((dt, round(rate * 100.0, 2), nd))

    tt_baseline = taptap_settled[:-1][-7:]
    tb_baseline = tapdb_settled[:-1][-7:]
    tt_by_dt = {dt: (v, nd) for dt, v, nd in taptap_settled}
    tb_by_dt = {dt: (v, nd) for dt, v, nd in tapdb_settled}
    common_dates = sorted(set(tt_by_dt) & set(tb_by_dt))

    latest_common_date = common_dates[-1] if common_dates else None
    delta_pp = None
    new_dev_ratio = None
    population_comparable = False
    comparison_status = "missing_common_date"
    if latest_common_date:
        tt_v, tt_nd = tt_by_dt[latest_common_date]
        tb_v, tb_nd = tb_by_dt[latest_common_date]
        delta_pp = round(tt_v - tb_v, 2)
        if min(tt_nd, tb_nd) > 0:
            new_dev_ratio = round(max(tt_nd, tb_nd) / min(tt_nd, tb_nd), 2)
            population_comparable = new_dev_ratio <= 1.25
        comparison_status = "comparable" if population_comparable else "scope_unverified"

    tt_status = "ok" if taptap_settled else ("unknown_denominator" if tt_saw_unknown_denom else ("insufficient_sample" if tt_saw_insufficient else "empty"))
    tb_status = "ok" if tapdb_settled else ("unknown_denominator" if tb_saw_unknown_denom else ("insufficient_sample" if tb_saw_insufficient else "empty"))

    return {
        "settled_cutoff": settled_cutoff,
        "taptap_status": tt_status,
        "tapdb_status": tb_status,
        "taptap_latest": {"date": taptap_settled[-1][0], "d1_pct": taptap_settled[-1][1], "new_devices": taptap_settled[-1][2]} if taptap_settled else None,
        "taptap_avg_pct": round(sum(v for _, v, _ in taptap_settled) / len(taptap_settled), 2) if taptap_settled else None,
        "taptap_baseline_avg_pct": round(sum(v for _, v, _ in tt_baseline) / len(tt_baseline), 2) if tt_baseline else None,
        "taptap_settled_days": len(taptap_settled),
        "taptap_baseline_days": len(tt_baseline),
        "tapdb_latest": {"date": tapdb_settled[-1][0], "d1_pct": tapdb_settled[-1][1], "new_devices": tapdb_settled[-1][2]} if tapdb_settled else None,
        "tapdb_avg_pct": round(sum(v for _, v, _ in tapdb_settled) / len(tapdb_settled), 2) if tapdb_settled else None,
        "tapdb_baseline_avg_pct": round(sum(v for _, v, _ in tb_baseline) / len(tb_baseline), 2) if tb_baseline else None,
        "tapdb_settled_days": len(tapdb_settled),
        "tapdb_baseline_days": len(tb_baseline),
        "latest_common_date": latest_common_date,
        "delta_pp": delta_pp,
        "new_device_ratio": new_dev_ratio,
        "population_comparable": population_comparable,
        "comparison_status": comparison_status,
    }


def _select_build_pair(
    tapdb: dict[str, Any],
    tcfg: dict[str, Any],
    top_ev: str,
    bld_min_n: int,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str]:
    """Identify (current_build, previous_build, status) safely without trusting traffic volume as version order."""
    builds = [b for b in (tapdb.get("builds") or []) if str(b.get("build_id") or "").strip().lower() not in INVALID_BUILD_IDS]
    by_id = {b["build_id"]: b for b in builds}

    cur_id = str(tcfg.get("current_build_id") or "").strip()
    prev_id = str(tcfg.get("baseline_build_id") or "").strip()
    if cur_id and prev_id:
        cur_b, prev_b = by_id.get(cur_id), by_id.get(prev_id)
        if not cur_b or not prev_b:
            return (None, None, "insufficient_sample")
        if (cur_b.get(top_ev) or 0) < bld_min_n or (prev_b.get(top_ev) or 0) < bld_min_n:
            return (None, None, "insufficient_sample")
        return (cur_b, prev_b, "ok")

    order = [str(x).strip() for x in (tcfg.get("build_order") or []) if str(x).strip()]
    if order:
        ordered_eligible = [by_id[bid] for bid in order if bid in by_id and (by_id[bid].get(top_ev) or 0) >= bld_min_n]
        if len(ordered_eligible) >= 2:
            return (ordered_eligible[0], ordered_eligible[1], "ok")
        return (None, None, "insufficient_sample")

    eligible = [b for b in builds if (b.get(top_ev) or 0) >= bld_min_n]
    if len(eligible) < 2:
        return (None, None, "insufficient_sample")

    dated = [b for b in eligible if b.get("last_seen_date")]
    if len(dated) < 2:
        return (None, None, "unknown_build_order")
    dated.sort(key=lambda r: (r.get("last_seen_date") or "", r.get("first_seen_date") or ""), reverse=True)
    cur_b, prev_b = dated[0], dated[1]
    cur_key = (cur_b.get("last_seen_date") or "", cur_b.get("first_seen_date") or "")
    prev_key = (prev_b.get("last_seen_date") or "", prev_b.get("first_seen_date") or "")
    if cur_key <= prev_key:
        return (None, None, "ambiguous_build_order")
    return (cur_b, prev_b, "ok")


def evaluate_rules_detailed(
    snapshot: dict[str, Any],
    cfg: dict[str, Any],
    now_dt: datetime,
    ua_patch_ok: bool = True,
) -> dict[str, Any]:
    """Evaluate all deterministic rules and return explicit rule_states (FIRING/HEALTHY/UNKNOWN/INSUFFICIENT_SAMPLE/NOT_APPLICABLE)."""
    rules = cfg.get("rules") or {}
    tcfg = cfg.get("tapdb") or {}
    mcfg = cfg.get("metrics") or {}
    tapdb = snapshot.get("tapdb") or {}
    taptap = snapshot.get("taptap_cli") or {}
    meta = snapshot.get("meta") or {}
    mode = meta.get("mode", "daily")
    cstatus = snapshot.get("collection_status") or meta.get("collection_status") or {}
    alerts: list[dict[str, Any]] = []
    rule_states: dict[str, str] = {}

    def emit(alert: dict[str, Any]) -> None:
        alerts.append(alert)
        rule_states[alert["rule_id"]] = "FIRING"

    if ua_patch_ok:
        rule_states["tapdb_ua_patch_missing"] = "HEALTHY"
    else:
        emit({
            "rule_id": "tapdb_ua_patch_missing",
            "severity": "P1",
            "category": "工具链告警",
            "title": "tapdb-data-analysis 的 evtapi_post 缺少 User-Agent 补丁",
            "evidence": "evtapi_post 未包含 User-Agent，event_analysis 可能被 Cloudflare 403(1010) 拦截",
            "metric": "missing UA",
            "numeric_value": 1.0,
            "worse_direction": "higher",
        })

    snap_errors = snapshot.get("errors") or []
    if snap_errors:
        srcs = ", ".join(str(e.get("source") or "unknown") for e in snap_errors[:4])
        emit({
            "rule_id": "data_collection_error",
            "severity": "P1",
            "category": "采集异常",
            "title": f"{len(snap_errors)} 个数据源采集失败",
            "evidence": f"异常数据源：{srcs}",
            "metric": f"{len(snap_errors)} errors",
            "numeric_value": float(len(snap_errors)),
            "worse_direction": "higher",
        })
    else:
        rule_states["data_collection_error"] = "HEALTHY"

    # 1 & 2. Live alert-mode rules
    if mode == "alert":
        bury_today = tapdb.get("bury_today")
        bury_today_ok = cstatus.get("tapdb.bury_today") != "error" and isinstance(bury_today, dict) and "detail" in bury_today
        today_detail = {row.get("eventName"): row for row in (bury_today or {}).get("detail") or []}
        for cp in rules.get("today_checkpoints") or []:
            hour = int(cp.get("hour", 24))
            metric = cp.get("metric", "launch")
            min_count = int(cp.get("min_count", 0))
            rid = f"today_checkpoint_{metric}_{hour}"
            if now_dt.hour < hour:
                rule_states[rid] = "NOT_APPLICABLE"
                continue
            if not bury_today_ok:
                rule_states[rid] = "UNKNOWN"
                continue
            cur = int((today_detail.get(metric) or {}).get("receive") or 0)
            if cur < min_count:
                emit({
                    "rule_id": rid,
                    "severity": "P0",
                    "category": "实时时点下限",
                    "title": f"{cp.get('label') or metric} 未达标（当前 {cur} < {min_count}）",
                    "evidence": f"截至 {now_dt.strftime('%H:%M')}，今日 `{metric}` 接收 {cur} 条，低于 {hour}:00 下限 {min_count}",
                    "metric": f"{cur}/{min_count}",
                    "numeric_value": float(cur),
                    "worse_direction": "lower",
                })
            else:
                rule_states[rid] = "HEALTHY"

        # 2. Same-hour-of-day drop comparing completed hours (hr < now_dt.hour) only
        drop_min_hour = int(rules.get("today_login_drop_min_hour", 14))
        drop_pct = float(rules.get("today_login_drop_vs_7d_pct", 50.0))
        min_prior_days = int(rules.get("today_login_drop_min_prior_days", 2))
        min_baseline_cum = int(rules.get("today_login_drop_min_baseline", 20))
        raw_hourly = tapdb.get("hourly_launch") or {}
        hourly_by_date: dict[str, dict[int, int]] = {}
        for dt, hrs in raw_hourly.items():
            if not isinstance(hrs, dict):
                continue
            norm: dict[int, int] = {}
            for hr_k, cnt_v in hrs.items():
                try:
                    hr_i = int(hr_k)
                except (TypeError, ValueError):
                    continue
                cnt_i = to_int_strict(cnt_v)
                if cnt_i is not None:
                    norm[hr_i] = cnt_i
            if norm:
                hourly_by_date[str(dt)] = norm

        today_str = now_dt.strftime("%Y-%m-%d")
        if now_dt.hour < drop_min_hour or now_dt.hour <= 0:
            rule_states["today_same_hour_login_drop"] = "NOT_APPLICABLE"
        elif cstatus.get("tapdb.hourly_launch") == "error" or not hourly_by_date:
            rule_states["today_same_hour_login_drop"] = "UNKNOWN"
        else:
            cur_cum = sum(v for hr, v in (hourly_by_date.get(today_str) or {}).items() if 0 <= hr < now_dt.hour)
            prior_cums = []
            for dt, hrs in hourly_by_date.items():
                if dt >= today_str:
                    continue
                # Require full-day or completed-window activity on baseline day
                if sum(hrs.values()) <= 0:
                    continue
                prior_cums.append(sum(v for hr, v in hrs.items() if 0 <= hr < now_dt.hour))
            if len(prior_cums) < min_prior_days:
                rule_states["today_same_hour_login_drop"] = "INSUFFICIENT_SAMPLE"
            else:
                avg_cum = sum(prior_cums) / len(prior_cums)
                if avg_cum < min_baseline_cum:
                    rule_states["today_same_hour_login_drop"] = "INSUFFICIENT_SAMPLE"
                else:
                    pct_raw = (avg_cum - cur_cum) * 100.0 / avg_cum
                    if pct_raw >= drop_pct:
                        pct_val = round(pct_raw, 1)
                        emit({
                            "rule_id": "today_same_hour_login_drop",
                            "severity": "P0",
                            "category": "同时段活跃暴跌",
                            "title": f"今日截至 {now_dt.hour:02d}:00 完整小时触发较前 {len(prior_cums)} 日同时段跌 {pct_val}%",
                            "evidence": f"今日 00:00~{now_dt.hour:02d}:00 累计 {cur_cum} 次 vs 前 {len(prior_cums)} 日同时段均值 {avg_cum:.1f} 次",
                            "metric": f"-{pct_val}% ({cur_cum} vs {avg_cum:.1f})",
                            "numeric_value": float(pct_val),
                            "worse_direction": "higher",
                        })
                    else:
                        rule_states["today_same_hour_login_drop"] = "HEALTHY"

    # 3. Ingestion storeFail / storeMistake
    store_fail_max = int(rules.get("store_fail_max", 0))
    custom_set = set(tcfg.get("custom_events") or [])
    bury_win = tapdb.get("bury_window")
    if cstatus.get("tapdb.bury_window") == "error" or not isinstance(bury_win, dict) or "detail" not in bury_win:
        rule_states["ingestion_store_fail"] = "UNKNOWN"
    else:
        win_detail = {row.get("eventName"): row for row in bury_win.get("detail") or []}
        bad_ingest = []
        for ename in sorted(custom_set):
            row = win_detail.get(ename) or {}
            sf = int(row.get("storeFail") or 0)
            sm = int(row.get("storeMistake") or 0)
            if sf > store_fail_max or sm > 0:
                bad_ingest.append(f"{ename}(fail={sf},mistake={sm})")
        if bad_ingest:
            emit({
                "rule_id": "ingestion_store_fail",
                "severity": "P0",
                "category": "埋点入库异常",
                "title": f"{len(bad_ingest)} 个自定义事件存在入库失败/异常",
                "evidence": "、".join(bad_ingest),
                "metric": f"{len(bad_ingest)} events",
                "numeric_value": float(len(bad_ingest)),
                "worse_direction": "higher",
            })
        else:
            rule_states["ingestion_store_fail"] = "HEALTHY"

    # 4. Dual-source D1 retention floor & drop (baseline excludes target date; preserves genuine 0%)
    d1_min = float(rules.get("d1_retention_min_pct", 5.0))
    d1_drop = float(rules.get("d1_retention_drop_vs_7d_pct", 30.0))
    ret_min_nd = int(rules.get("retention_min_new_devices", 30))
    drop_min_days = int(rules.get("retention_drop_min_baseline_days", 2))
    xcheck = snapshot.get("retention_crosscheck") or compute_retention_crosscheck(tapdb, taptap, ret_min_nd, now_dt)
    taptap_latest = xcheck.get("taptap_latest")
    tapdb_latest = xcheck.get("tapdb_latest")
    tt_baseline_avg = xcheck.get("taptap_baseline_avg_pct")
    tt_baseline_days = int(xcheck.get("taptap_baseline_days") or 0)

    if cstatus.get("taptap.mini_ret") == "error" or cstatus.get("taptap.mini_device") == "error":
        rule_states["d1_retention_floor"] = "UNKNOWN"
        rule_states["d1_retention_drop"] = "UNKNOWN"
    elif not taptap_latest:
        tt_st = xcheck.get("taptap_status")
        st = "UNKNOWN" if tt_st == "unknown_denominator" else ("INSUFFICIENT_SAMPLE" if tt_st == "insufficient_sample" else "UNKNOWN")
        rule_states["d1_retention_floor"] = st
        rule_states["d1_retention_drop"] = st
    else:
        ldate, ld1, lnd = taptap_latest["date"], float(taptap_latest["d1_pct"]), int(taptap_latest["new_devices"])
        if ld1 < d1_min:
            emit({
                "rule_id": "d1_retention_floor",
                "severity": "P0",
                "category": "留存红线",
                "title": f"TapTap 最新已结算日({ldate})次留 {ld1:.2f}% (< {d1_min}%)",
                "evidence": f"{ldate} 新增 {lnd} 设备次留 {ld1:.2f}%（前 {tt_baseline_days} 日基线均值 {tt_baseline_avg if tt_baseline_avg is not None else '-'}%；TapDB 最新 {tapdb_latest['d1_pct'] if tapdb_latest else '-'}%）",
                "metric": f"{ld1:.2f}%",
                "numeric_value": ld1,
                "worse_direction": "lower",
            })
            rule_states["d1_retention_drop"] = "HEALTHY"
        else:
            rule_states["d1_retention_floor"] = "HEALTHY"
            if tt_baseline_days < drop_min_days or tt_baseline_avg is None or tt_baseline_avg <= 0:
                rule_states["d1_retention_drop"] = "INSUFFICIENT_SAMPLE"
            elif (tt_baseline_avg - ld1) * 100.0 / tt_baseline_avg >= d1_drop:
                drop_r = round((tt_baseline_avg - ld1) * 100.0 / tt_baseline_avg, 1)
                emit({
                    "rule_id": "d1_retention_drop",
                    "severity": "P1",
                    "category": "留存下跌",
                    "title": f"TapTap 最新已结算日({ldate})次留较前 {tt_baseline_days} 日基线跌 {drop_r}%",
                    "evidence": f"{ldate} 次留 {ld1:.2f}% vs 前 {tt_baseline_days} 日独立基线均值 {tt_baseline_avg:.2f}%",
                    "metric": f"{ld1:.2f}% (-{drop_r}%)",
                    "numeric_value": ld1,
                    "worse_direction": "lower",
                })
            else:
                rule_states["d1_retention_drop"] = "HEALTHY"

    if cstatus.get("tapdb.retention") == "error":
        rule_states["tapdb_d1_retention_floor"] = "UNKNOWN"
    elif not tapdb_latest:
        tb_st = xcheck.get("tapdb_status")
        rule_states["tapdb_d1_retention_floor"] = "UNKNOWN" if tb_st == "unknown_denominator" else ("INSUFFICIENT_SAMPLE" if tb_st == "insufficient_sample" else "UNKNOWN")
    elif float(tapdb_latest["d1_pct"]) < d1_min:
        emit({
            "rule_id": "tapdb_d1_retention_floor",
            "severity": "P0",
            "category": "TapDB 留存红线",
            "title": f"TapDB 最新({tapdb_latest['date']})设备次留仅 {tapdb_latest['d1_pct']:.2f}% (< {d1_min}%)",
            "evidence": f"{tapdb_latest['date']} TapDB 新增 {tapdb_latest['new_devices']} 设备，DR1={tapdb_latest['d1_pct']:.2f}%",
            "metric": f"{tapdb_latest['d1_pct']:.2f}%",
            "numeric_value": float(tapdb_latest["d1_pct"]),
            "worse_direction": "lower",
        })
    else:
        rule_states["tapdb_d1_retention_floor"] = "HEALTHY"

    # 5. Start rate floor (complete days only, genuine 0% allowed, missing denominator -> UNKNOWN)
    start_min = float(rules.get("start_rate_min_pct", 85.0))
    start_min_dev = int(rules.get("start_rate_min_devices", 30))
    today_str = now_dt.strftime("%Y-%m-%d")
    mini_dev_series = ((taptap.get("metrics") or {}).get("mini_device") or {}).get("series") or []
    active_by_dt = {
        str(r.get("timestamp")): to_int_strict((r.get("values") or {}).get("active_device_num"))
        for r in mini_dev_series
        if r.get("timestamp")
    }
    mini_conv_series = ((taptap.get("metrics") or {}).get("mini_conversion") or {}).get("series") or []
    conv_complete = []
    for r in sorted(mini_conv_series, key=lambda x: str(x.get("timestamp") or "")):
        dt = str(r.get("timestamp") or "").strip()[:10]
        val = to_num_strict((r.get("values") or {}).get("mini_app_start_rate"))
        if dt and dt < today_str and val is not None:
            conv_complete.append((dt, val, active_by_dt.get(dt)))

    if cstatus.get("taptap.mini_conversion") == "error" or cstatus.get("taptap.mini_device") == "error":
        rule_states["start_rate_low"] = "UNKNOWN"
    elif not conv_complete:
        rule_states["start_rate_low"] = "UNKNOWN"
    else:
        s_date, s_val, s_dev = conv_complete[-1]
        if s_dev is None:
            rule_states["start_rate_low"] = "UNKNOWN"
        elif s_dev < start_min_dev:
            rule_states["start_rate_low"] = "INSUFFICIENT_SAMPLE"
        elif s_val < start_min:
            emit({
                "rule_id": "start_rate_low",
                "severity": "P1",
                "category": "启动转化",
                "title": f"{s_date} 小游戏启动率跌至 {s_val:.0f}% (< {start_min:.0f}%)",
                "evidence": f"{s_date} 活跃 {s_dev} 设备，启动率 {s_val:.0f}%（阈值 {start_min:.0f}%）",
                "metric": f"{s_val:.0f}%",
                "numeric_value": float(s_val),
                "worse_direction": "lower",
            })
        else:
            rule_states["start_rate_low"] = "HEALTHY"

    # 6. Brutal segments (unrounded comparison, attempt + device min guards)
    seg_min_rate = float(rules.get("brutal_segment_pass_rate_min_pct", 60.0))
    seg_p0_max = float(rules.get("brutal_segment_p0_max_pct", 35.0))
    seg_min_n = int(rules.get("brutal_segment_min_sample", 20))
    seg_min_dev = int(rules.get("brutal_segment_min_devices", 5))
    segs = tapdb.get("segments") or []
    for seg in segs:
        rid = f"brutal_segment_{seg['seg']}"
        total = to_int_strict(seg.get("total")) or 0
        dev_lb = to_int_strict(seg.get("devices"))
        raw_rate = seg.get("pass_rate_raw")
        if raw_rate is None:
            raw_rate = to_num_strict(seg.get("pass_rate"))
        if raw_rate is None or cstatus.get("tapdb.segments") == "error":
            rule_states[rid] = "UNKNOWN"
            continue
        if total < seg_min_n or (dev_lb is not None and dev_lb < seg_min_dev):
            rule_states[rid] = "INSUFFICIENT_SAMPLE"
            continue
        if float(raw_rate) < seg_min_rate:
            ci_l, ci_h = seg.get("ci95", [None, None])
            ci_txt = f"[{ci_l}%, {ci_h}%]" if ci_l is not None and ci_h is not None else "无法计算"
            dev_txt = f"，涉及 ≥{dev_lb} 台设备" if dev_lb is not None else ""
            emit({
                "rule_id": rid,
                "severity": "P0" if float(raw_rate) < seg_p0_max else "P1",
                "category": "魔鬼关卡",
                "title": f"{seg['label']} 已结算结局完成占比仅 {seg['pass_rate']}% ({seg['passed']}/{total})",
                "evidence": f"结局占比：完成 {seg['passed']} / 已记结局 {total}（跳过 {seg['skipped']}）{dev_txt}，事件级参考 95% Wilson CI {ci_txt}",
                "metric": f"{seg['pass_rate']}%",
                "numeric_value": float(raw_rate),
                "worse_direction": "lower",
            })
        else:
            rule_states[rid] = "HEALTHY"

    # 7. High-fail gameplay mode (unrounded + device guard)
    fail_max = float(rules.get("high_fail_mode_max_pct", 70.0))
    fail_min_n = int(rules.get("high_fail_mode_min_sample", 15))
    fail_min_dev = int(rules.get("high_fail_mode_min_devices", 5))
    mode_fail = tapdb.get("mode_fail_summary") or {}
    if cstatus.get("tapdb.mode_fail") == "error":
        rule_states["high_fail_mode"] = "UNKNOWN"
    elif mode_fail:
        mf_tot = to_int_strict(mode_fail.get("total")) or 0
        mf_dev = to_int_strict(mode_fail.get("devices"))
        mf_raw = mode_fail.get("fail_rate_raw")
        if mf_raw is None:
            mf_raw = to_num_strict(mode_fail.get("fail_rate"))
        if mf_raw is None:
            rule_states["high_fail_mode"] = "UNKNOWN"
        elif mf_tot < fail_min_n or (mf_dev is not None and mf_dev < fail_min_dev):
            rule_states["high_fail_mode"] = "INSUFFICIENT_SAMPLE"
        elif float(mf_raw) > fail_max:
            top_reason = (tapdb.get("mode_fail_reasons") or [{}])[0]
            ci_l, ci_h = mode_fail.get("fail_ci95", [None, None])
            ci_txt = f"[{ci_l}%, {ci_h}%]" if ci_l is not None and ci_h is not None else "无法计算"
            dev_txt = f"（涉及 ≥{mf_dev} 台设备）" if mf_dev is not None else ""
            emit({
                "rule_id": "high_fail_mode",
                "severity": "P0",
                "category": "高败率玩法",
                "title": f"{mode_fail.get('title', '专项玩法')} 失败率高达 {mode_fail['fail_rate']}% ({mode_fail['fail']}/{mf_tot})",
                "evidence": f"成功 {mode_fail['done']} 次，失败 {mode_fail['fail']} 次{dev_txt}，事件级参考 95% Wilson CI {ci_txt}；主因：{top_reason.get('label', '未知')} ({top_reason.get('count', 0)} 次)",
                "metric": f"{mode_fail['fail_rate']}%",
                "numeric_value": float(mf_raw),
                "worse_direction": "higher",
            })
        else:
            rule_states["high_fail_mode"] = "HEALTHY"

    # 8. Slow load time (supports configured load event + unit normalization to ms)
    load_max_ms = float(rules.get("load_median_ms_max", 10000))
    load_min_n = int(rules.get("load_done_min_sample", 20))
    load_cfg = mcfg.get("load") or {}
    load_ev = str(load_cfg.get("event") or "load_done")
    load_dur = (tapdb.get("durations") or {}).get(load_ev) or {}
    if cstatus.get(f"tapdb.duration_{load_ev}") == "error":
        rule_states["slow_load_median"] = "UNKNOWN"
    elif load_dur:
        sample_n = to_int_strict(load_dur.get("samples"))
        if sample_n is None:
            sample_n = to_int_strict(load_dur.get("devices")) or 0
        med_ms = to_num_strict(load_dur.get("median_ms"))
        if med_ms is None:
            med_raw = to_num_strict(load_dur.get("median"))
            med_ms = _duration_to_ms(med_raw, str(load_cfg.get("unit") or load_dur.get("unit") or "ms"))
        avg_ms = to_num_strict(load_dur.get("avg_ms"))
        if avg_ms is None:
            avg_ms = _duration_to_ms(to_num_strict(load_dur.get("avg")), str(load_cfg.get("unit") or load_dur.get("unit") or "ms")) or 0.0
        min_ms = _duration_to_ms(to_num_strict(load_dur.get("min")), str(load_cfg.get("unit") or load_dur.get("unit") or "ms")) or 0.0
        if med_ms is None:
            rule_states["slow_load_median"] = "UNKNOWN"
        elif sample_n < load_min_n:
            rule_states["slow_load_median"] = "INSUFFICIENT_SAMPLE"
        elif med_ms > load_max_ms:
            emit({
                "rule_id": "slow_load_median",
                "severity": "P0",
                "category": "首屏加载过慢",
                "title": f"加载中位数 {med_ms / 1000.0:.1f}s (> {load_max_ms / 1000.0:.0f}s, n={sample_n})",
                "evidence": f"区间 `{load_ev}` 中位数 {med_ms:.0f}ms，均值 {avg_ms:.0f}ms，最快 {min_ms:.0f}ms",
                "metric": f"{med_ms / 1000.0:.1f}s",
                "numeric_value": float(med_ms),
                "worse_direction": "higher",
            })
        else:
            rule_states["slow_load_median"] = "HEALTHY"

    # 9. Build regression (explicit order or strictly newer seen dates, never sorted by traffic volume)
    bld_pp = float(rules.get("build_regression_pp", 10.0))
    bld_min_n = int(rules.get("build_regression_min_sample", 30))
    build_events = tcfg.get("build_compare_events") or ["launch", "load_done"]
    top_ev = build_events[0] if build_events else "launch"
    cur_b, prev_b, b_status = _select_build_pair(tapdb, tcfg, top_ev, bld_min_n)
    if cstatus.get("tapdb.builds") == "error" or cstatus.get("tapdb.build_dates") == "error":
        for ename in build_events[1:]:
            rule_states[f"build_regression_{ename}"] = "UNKNOWN"
    elif b_status != "ok" or not cur_b or not prev_b:
        st = "UNKNOWN" if "unknown" in b_status or "ambiguous" in b_status else "INSUFFICIENT_SAMPLE"
        for ename in build_events[1:]:
            rule_states[f"build_regression_{ename}"] = st
    else:
        for ename in build_events[1:]:
            rid = f"build_regression_{ename}"
            cur_rate = cur_b.get(f"{ename}_rate_raw")
            if cur_rate is None:
                cur_rate = to_num_strict(cur_b.get(f"{ename}_rate"))
            prev_rate = prev_b.get(f"{ename}_rate_raw")
            if prev_rate is None:
                prev_rate = to_num_strict(prev_b.get(f"{ename}_rate"))
            if cur_rate is None or prev_rate is None:
                rule_states[rid] = "UNKNOWN"
                continue
            diff = float(prev_rate) - float(cur_rate)
            if diff >= bld_pp:
                ci_cur = wilson_ci(cur_b.get(ename), cur_b.get(top_ev))
                ci_prev = wilson_ci(prev_b.get(ename), prev_b.get(top_ev))
                emit({
                    "rule_id": rid,
                    "severity": "P0",
                    "category": "版本回归",
                    "title": f"新版本 {cur_b['build_id']} {ename} 较 {prev_b['build_id']} 下跌 {diff:.1f}pp",
                    "evidence": (
                        f"{cur_b['build_id']}={cur_b.get(f'{ename}_rate')}% ({cur_b.get(ename)}/{cur_b.get(top_ev)}, CI {ci_cur}) "
                        f"vs {prev_b['build_id']}={prev_b.get(f'{ename}_rate')}% ({prev_b.get(ename)}/{prev_b.get(top_ev)}, CI {ci_prev})"
                    ),
                    "metric": f"-{diff:.1f}pp",
                    "numeric_value": float(diff),
                    "worse_direction": "higher",
                })
            else:
                rule_states[rid] = "HEALTHY"

    # 10. Recent negative reviews (distinguish newly created vs edited)
    neg_hours = int(rules.get("negative_review_hours", 48))
    cutoff_ts = now_dt.timestamp() - neg_hours * 3600
    if cstatus.get("taptap.reviews") == "error":
        rule_states["recent_negative_reviews"] = "UNKNOWN"
    else:
        neg_reviews = [r for r in (taptap.get("reviews") or []) if int(r.get("score") or 5) <= 2 and int(r.get("updated_time") or 0) >= cutoff_ts]
        if neg_reviews:
            new_cnt = sum(1 for r in neg_reviews if int(r.get("created_time") or 0) >= cutoff_ts)
            upd_cnt = len(neg_reviews) - new_cnt
            snippets = "; ".join(f"[{r.get('score')}★ {r.get('device')}] {r.get('contents')[:40]}" for r in neg_reviews[:3])
            emit({
                "rule_id": "recent_negative_reviews",
                "severity": "P1",
                "category": "近期差评",
                "title": f"近 {neg_hours} 小时出现 {len(neg_reviews)} 条 1-2★ 差评（新发 {new_cnt} / 修改 {upd_cnt}）",
                "evidence": snippets,
                "metric": f"{len(neg_reviews)} 条",
                "numeric_value": float(len(neg_reviews)),
                "worse_direction": "higher",
            })
        else:
            rule_states["recent_negative_reviews"] = "HEALTHY"

    return {"alerts": alerts, "rule_states": rule_states}


def evaluate_rules(snapshot: dict[str, Any], cfg: dict[str, Any], now_dt: datetime, ua_patch_ok: bool = True) -> list[dict[str, Any]]:
    return evaluate_rules_detailed(snapshot, cfg, now_dt, ua_patch_ok=ua_patch_ok)["alerts"]


def _degraded_significantly(prev_val: Any, cur_val: Any, direction: str | None, pct_threshold: float) -> bool:
    if prev_val is None or cur_val is None or not direction:
        return False
    p = float(prev_val)
    c = float(cur_val)
    base = max(abs(p), 1e-6)
    if direction == "lower":
        return ((p - c) * 100.0 / base) >= pct_threshold
    if direction == "higher":
        return ((c - p) * 100.0 / base) >= pct_threshold
    return False


def _load_state_with_recovery(state_path: Path, now_dt: datetime) -> tuple[dict[str, Any], dict[str, Any] | None]:
    if not state_path.exists():
        return ({"last_observed": {}, "last_delivered": {}, "pending_notifications": []}, None)
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("state JSON root must be an object")
        # Support migrating legacy single `last_sent` dict cleanly
        if "last_observed" not in raw and "last_sent" in raw:
            raw["last_observed"] = raw.get("last_sent") or {}
        raw.setdefault("last_observed", {})
        raw.setdefault("last_delivered", {})
        raw.setdefault("pending_notifications", [])
        return (raw, None)
    except Exception as exc:
        backup = state_path.with_name(f"{state_path.name}.corrupt.{int(now_dt.timestamp())}")
        try:
            os.replace(state_path, backup)
        except OSError:
            pass
        corrupt_alert = {
            "rule_id": "state_file_corrupt",
            "severity": "P1",
            "category": "巡检状态异常",
            "title": "告警状态文件损坏并已隔离备份",
            "evidence": f"已将损坏状态备份至 {backup.name}（原因：{exc}）",
            "metric": "corrupt",
            "numeric_value": 1.0,
            "worse_direction": "higher",
        }
        return ({"last_observed": {}, "last_delivered": {}, "pending_notifications": []}, corrupt_alert)


def _evaluate_bucket_cooldown(
    alerts: list[dict[str, Any]],
    bucket: dict[str, Any],
    rule_states: dict[str, str] | None,
    rules: dict[str, Any],
    now_dt: datetime,
    no_cooldown: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    sev_cooldowns = rules.get("cooldown_hours_by_severity") or {"P0": 6, "P1": 12, "P2": 24}
    default_cd = float(rules.get("alert_cooldown_hours", 12))
    degrade_pct = float(rules.get("degradation_retrigger_pct", 20.0))

    now_ts = now_dt.timestamp()
    active_ids = {a["rule_id"] for a in alerts}
    next_bucket = {k: dict(v) for k, v in bucket.items()}

    recovered: list[dict[str, Any]] = []
    for old_id, prev in list(next_bucket.items()):
        if old_id in active_ids:
            continue
        # Only recover when explicitly HEALTHY (or legacy calls without rule_states); UNKNOWN/INSUFFICIENT_SAMPLE preserves state!
        st = rule_states.get(old_id) if rule_states is not None else "HEALTHY"
        if st == "HEALTHY":
            recovered.append({
                "rule_id": old_id,
                "title": f"{prev.get('title') or old_id} 已恢复正常",
                "previous_metric": prev.get("metric"),
                "previous_severity": prev.get("severity"),
                "recovered_at": now_dt.isoformat(),
            })
            del next_bucket[old_id]

    new_alerts: list[dict[str, Any]] = []
    suppressed: list[dict[str, Any]] = []
    for a in alerts:
        rid = a["rule_id"]
        sev = a.get("severity", "P1")
        cd_hours = float(sev_cooldowns.get(sev, default_cd))
        prev = next_bucket.get(rid) or {}
        prev_ts = float(prev.get("ts") or 0.0)
        in_cooldown = (not no_cooldown) and prev_ts > 0 and (now_ts - prev_ts) < cd_hours * 3600.0
        escalated = bool(prev) and SEVERITY_RANK.get(sev, 1) > SEVERITY_RANK.get(str(prev.get("severity") or "P2"), 1)
        degraded = _degraded_significantly(prev.get("numeric_value"), a.get("numeric_value"), a.get("worse_direction"), degrade_pct)

        if in_cooldown and not escalated and not degraded:
            sup_item = dict(a)
            sup_item["cooldown_until"] = datetime.fromtimestamp(prev_ts + cd_hours * 3600.0, tz=now_dt.tzinfo or TZ_CST).isoformat()
            suppressed.append(sup_item)
        else:
            item = dict(a)
            if in_cooldown and escalated:
                item["retriggered_by_escalation"] = True
            if in_cooldown and degraded:
                item["retriggered_by_degradation"] = True
            new_alerts.append(item)
            next_bucket[rid] = {
                "ts": now_ts,
                "at": now_dt.isoformat(),
                "severity": sev,
                "title": a.get("title"),
                "metric": a.get("metric"),
                "numeric_value": a.get("numeric_value"),
            }

    return (new_alerts, suppressed, recovered, next_bucket)


def _check_webhook_response(raw_body: str) -> tuple[bool, str]:
    body = (raw_body or "").strip()
    if not body:
        return (True, "")
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return (True, "")
    if isinstance(parsed, dict):
        for key in ("code", "errcode", "StatusCode", "status_code"):
            if key not in parsed:
                continue
            val = parsed[key]
            if val is None:
                continue
            if isinstance(val, bool):
                if val is False:
                    return (False, "biz_error")
                continue
            if isinstance(val, int):
                if val == 0:
                    continue
                if -10**9 <= val <= 10**9:
                    return (False, f"{key}={val}")
                return (False, "biz_error")
            if isinstance(val, float):
                if val == 0.0:
                    continue
                return (False, "biz_error")
            if isinstance(val, str):
                s = val.strip()
                if s.lower() in {"0", "ok", "success"}:
                    continue
                if re.fullmatch(r"-?[0-9]{1,10}", s) and -10**9 <= int(s) <= 10**9:
                    return (False, f"{key}={s}")
                return (False, "biz_error")
            return (False, "biz_error")
        if parsed.get("ok") is False or parsed.get("success") is False:
            return (False, "biz_error")
    return (True, "")


def send_notifications(cfg: dict[str, Any], summary: dict[str, Any]) -> dict[str, Any]:
    ncfg = cfg.get("notify") or {}
    webhook = str(ncfg.get("webhook_url") or "").strip()
    target = str(ncfg.get("grok_bot_target") or "").strip()
    results: list[str] = []

    if not summary.get("new_alert_count") and not summary.get("recovered_alert_count"):
        return {"ok": True, "attempted": False, "channels": results}

    if not webhook and not target:
        return {"ok": False, "attempted": False, "error": "notify enabled but no webhook_url or grok_bot_target configured", "channels": []}

    lines = [f"[{cfg.get('game_name')}] 巡检提醒 ({summary.get('window')})"]
    for a in summary.get("alerts") or []:
        lines.append(f"- [{a['severity']}] {a['title']} ({a.get('metric', '')})")
    for r in summary.get("recovered_alerts") or []:
        lines.append(f"- [RECOVERED] {r['title']}")
    text = "\n".join(lines)

    all_ok = True
    if webhook:
        try:
            body = json.dumps({"msg_type": "text", "content": {"text": text}, "summary": summary}, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(webhook, data=body, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=15) as resp:
                status_code = getattr(resp, "status", 200)
                raw = resp.read().decode("utf-8", errors="ignore")
                biz_ok, biz_err = _check_webhook_response(raw)
                if 200 <= status_code < 300 and biz_ok:
                    results.append("webhook:ok")
                else:
                    all_ok = False
                    results.append(f"webhook_error:http={status_code} {biz_err}".strip())
        except Exception as exc:
            all_ok = False
            results.append(f"webhook_error:{type(exc).__name__}")

    if target:
        try:
            proc = subprocess.run(["grok-bot", "send", target, text], capture_output=True, text=True, timeout=20)
            if proc.returncode == 0:
                results.append("grok-bot:ok")
            else:
                all_ok = False
                results.append(f"grok-bot_error:exit={proc.returncode}")
        except Exception as exc:
            all_ok = False
            results.append(f"grok-bot_error:{type(exc).__name__}")

    return {"ok": all_ok, "attempted": True, "channels": results}


def apply_cooldown(
    alerts: list[dict[str, Any]],
    mode: str,
    state_path: Path,
    rules: dict[str, Any],
    now_dt: datetime,
    no_cooldown: bool,
    rule_states: dict[str, str] | None = None,
    notify_enabled: bool | None = None,
    dry_run: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Apply locked atomic cooldown/escalation/recovery tracking without burning delivery cooldown on non-notify runs."""
    if mode != "alert":
        return (alerts, [], [])

    with file_lock(state_path.with_name(f"{state_path.name}.lock")):
        state, corrupt_alert = _load_state_with_recovery(state_path, now_dt)
        working_alerts = list(alerts)
        if corrupt_alert:
            working_alerts.append(corrupt_alert)

        # Observe bucket is always used when notify_enabled is False/None; notify_enabled=True tracks delivered bucket separately
        bucket_key = "last_delivered" if notify_enabled is True else "last_observed"
        new_alerts, suppressed, recovered, next_bucket = _evaluate_bucket_cooldown(
            working_alerts, state.get(bucket_key) or {}, rule_states, rules, now_dt, no_cooldown
        )
        if not dry_run:
            # Always keep last_observed up to date without overwriting last_delivered unless notify_enabled is True
            if notify_enabled is True:
                _, _, _, next_obs = _evaluate_bucket_cooldown(
                    working_alerts, state.get("last_observed") or {}, rule_states, rules, now_dt, no_cooldown
                )
                state["last_observed"] = next_obs
                state["last_delivered"] = next_bucket
            else:
                state["last_observed"] = next_bucket
            atomic_write_text(state_path, json.dumps(state, ensure_ascii=False, indent=2))
        return (new_alerts, suppressed, recovered)


def prune_old_reports(out_dir: Path, slug: str, keep_last_n: int) -> None:
    if keep_last_n <= 0 or not out_dir.is_dir():
        return
    for pattern in (f"{slug}-*-snapshot.json", f"{slug}-*-diagnosis.json", f"{slug}-*.html"):
        files = sorted(out_dir.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
        for old_file in files[keep_last_n:]:
            try:
                old_file.unlink()
            except OSError:
                pass


def _compute_health_status(alerts: list[dict[str, Any]], errors: list[dict[str, str]]) -> str:
    if any(a.get("severity") == "P0" for a in alerts):
        return "critical"
    if alerts or errors:
        return "warning"
    return "ok"


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect game analytics snapshot and evaluate dual-track rules.")
    parser.add_argument("--config", required=True, help="Path to game config JSON")
    parser.add_argument("--mode", choices=["daily", "alert"], default="daily")
    parser.add_argument("--days", type=int, default=7, help="Lookback window in days (default: 7, min: 1)")
    parser.add_argument("--out", default="", help="Optional explicit output snapshot JSON path")
    parser.add_argument("--state", default="", help="Optional alert cooldown state JSON path")
    parser.add_argument("--env-file", default=str(DEFAULT_ENV_FILE), help="Env file for TAPDB_MCP_KEY_CN/SG")
    parser.add_argument("--no-cooldown", action="store_true", help="Ignore cooldown in alert mode")
    parser.add_argument("--notify", action="store_true", help="Send webhook/grok-bot alert on new or recovered alerts")
    parser.add_argument("--dry-run", action="store_true", help="Run without writing snapshot/state or sending external notifications")
    parser.add_argument("--now", default="", help="Override current ISO timestamp (for testing)")
    args = parser.parse_args()

    if args.days < 1:
        parser.error("--days must be >= 1")

    load_env_file(Path(args.env_file).expanduser())
    cfg_path = Path(args.config).expanduser().resolve()
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    tz = resolve_tz(cfg.get("timezone"))

    if args.now:
        now_dt = datetime.fromisoformat(args.now)
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=tz)
        else:
            now_dt = now_dt.astimezone(tz)
    else:
        now_dt = datetime.now(tz)

    today_date = now_dt.strftime("%Y-%m-%d")
    end_dt = (now_dt - timedelta(days=1)) if args.mode == "daily" else now_dt
    end_date = end_dt.strftime("%Y-%m-%d")
    start_date = (end_dt - timedelta(days=args.days - 1)).strftime("%Y-%m-%d")

    slug = cfg.get("slug") or "game"
    out_dir = Path(cfg.get("output_dir") or (Path.home() / ".local" / "share" / "game-analytics-master" / slug)).expanduser()
    default_snap = (
        out_dir / f"{slug}-{end_date}-snapshot.json"
        if args.mode == "daily"
        else out_dir / f"{slug}-{today_date}-alert-{now_dt.strftime('%H%M%S')}-snapshot.json"
    )
    out_path = Path(args.out).expanduser().resolve() if args.out else default_snap.resolve()
    state_path = Path(args.state).expanduser().resolve() if args.state else (out_dir / f"{slug}-alert-state.json").resolve()

    errors: list[dict[str, str]] = []
    status_map: dict[str, str] = {}
    ua_ok = check_tapdb_ua_patch()
    code_ctx = resolve_code_context(cfg)
    tapdb_data = collect_tapdb(cfg, start_date, end_date, today_date, args.mode, errors, status_map, now_dt)
    taptap_data = collect_taptap_cli(cfg, start_date, end_date, errors, status_map, now_dt)

    tcfg = cfg.get("tapdb") or {}
    mcfg = cfg.get("metrics") or {}
    rules = cfg.get("rules") or {}
    ret_min_nd = int(rules.get("retention_min_new_devices", 30))
    ret_xcheck = compute_retention_crosscheck(tapdb_data, taptap_data, ret_min_nd, now_dt)

    load_metric_cfg = mcfg.get("load") or {"event": "load_done", "prop": "ms", "unit": "ms"}
    sess_metric_cfg = mcfg.get("session") or {"event": "session", "prop": "sec", "unit": "s"}

    snapshot: dict[str, Any] = {
        "meta": {
            "game_name": cfg.get("game_name"),
            "slug": slug,
            "timezone": str(cfg.get("timezone") or "Asia/Shanghai"),
            "mode": args.mode,
            "generated_at": now_dt.isoformat(),
            "start_date": start_date,
            "end_date": end_date,
            "today_date": today_date,
            "days": args.days,
            "ua_patch_ok": ua_ok,
            "code_context": code_ctx,
            "collection_status": status_map,
            "config_view": {
                "segment_title": (tcfg.get("segment_analysis") or {}).get("title") or "关卡通过 vs 跳过",
                "segment_pass_threshold_pct": rules.get("brutal_segment_pass_rate_min_pct", 60.0),
                "mode_fail_title": (tcfg.get("mode_fail_analysis") or {}).get("title") or "玩法失败",
                "milestone_prefix": (tcfg.get("milestone_analysis") or {}).get("label_prefix") or "里程碑:",
                "economy_prefix": (tcfg.get("economy_analysis") or {}).get("label_prefix") or "购买:",
                "build_dimension": str(mcfg.get("build_dimension") or tcfg.get("build_dimension") or "build_id"),
                "build_compare_events": tcfg.get("build_compare_events") or ["launch", "load_done"],
                "load_event": str(load_metric_cfg.get("event") or "load_done"),
                "load_unit": str(load_metric_cfg.get("unit") or "ms"),
                "session_event": str(sess_metric_cfg.get("event") or "session"),
                "session_unit": str(sess_metric_cfg.get("unit") or "s"),
                "session_label": str(sess_metric_cfg.get("label") or "切到后台会话"),
            },
        },
        "collection_status": status_map,
        "tapdb": tapdb_data,
        "taptap_cli": taptap_data,
        "retention_crosscheck": ret_xcheck,
        "errors": errors,
    }

    eval_out = evaluate_rules_detailed(snapshot, cfg, now_dt, ua_patch_ok=ua_ok)
    all_alerts = eval_out["alerts"]
    rule_states = eval_out["rule_states"]

    new_alerts: list[dict[str, Any]] = all_alerts
    suppressed_alerts: list[dict[str, Any]] = []
    recovered_alerts: list[dict[str, Any]] = []
    delivery_result: dict[str, Any] | None = None
    notify_exit_code = 0

    if args.mode == "alert":
        with file_lock(state_path.with_name(f"{state_path.name}.lock")):
            state, corrupt_alert = _load_state_with_recovery(state_path, now_dt)
            if corrupt_alert:
                all_alerts = list(all_alerts) + [corrupt_alert]
                rule_states[corrupt_alert["rule_id"]] = "FIRING"

            # Always compute observation suppression for display
            obs_new, obs_sup, obs_rec, next_obs = _evaluate_bucket_cooldown(
                all_alerts, state.get("last_observed") or {}, rule_states, rules, now_dt, args.no_cooldown
            )

            if args.notify:
                deliv_new, deliv_sup, deliv_rec, candidate_delivered = _evaluate_bucket_cooldown(
                    all_alerts, state.get("last_delivered") or {}, rule_states, rules, now_dt, args.no_cooldown
                )
                # Include previously queued undelivered notifications
                pending = list(state.get("pending_notifications") or [])
                queued_new = [p["payload"] for p in pending if p.get("kind") == "alert"]
                queued_rec = [p["payload"] for p in pending if p.get("kind") == "recovered"]
                combined_new = queued_new + deliv_new
                combined_rec = queued_rec + deliv_rec
                new_alerts, suppressed_alerts, recovered_alerts = deliv_new, deliv_sup, deliv_rec

                summary_for_send = {
                    "window": f"{start_date} ~ {end_date}",
                    "new_alert_count": len(combined_new),
                    "recovered_alert_count": len(combined_rec),
                    "alerts": [
                        {"rule_id": a["rule_id"], "severity": a["severity"], "title": a["title"], "metric": a["metric"]}
                        for a in combined_new
                    ],
                    "recovered_alerts": combined_rec,
                }
                if args.dry_run:
                    delivery_result = {"ok": True, "attempted": False, "dry_run": True, "channels": []}
                else:
                    delivery_result = send_notifications(cfg, summary_for_send)
                    if delivery_result.get("ok"):
                        state["last_delivered"] = candidate_delivered
                        state["pending_notifications"] = []
                    else:
                        notify_exit_code = 2
                        # Queue failed deliveries without consuming cooldown
                        existing_keys = {(p.get("kind"), p.get("id")) for p in pending}
                        for a in deliv_new:
                            k = ("alert", f"{a['rule_id']}:{now_dt.isoformat()}")
                            if k not in existing_keys:
                                pending.append({"kind": "alert", "id": k[1], "payload": a, "queued_at": now_dt.isoformat()})
                        for r in deliv_rec:
                            k = ("recovered", f"{r['rule_id']}:{now_dt.isoformat()}")
                            if k not in existing_keys:
                                pending.append({"kind": "recovered", "id": k[1], "payload": r, "queued_at": now_dt.isoformat()})
                        state["pending_notifications"] = pending[-50:]
            else:
                new_alerts, suppressed_alerts, recovered_alerts = obs_new, obs_sup, obs_rec

            if not args.dry_run:
                state["last_observed"] = next_obs
                atomic_write_text(state_path, json.dumps(state, ensure_ascii=False, indent=2))

    snapshot["rule_states"] = rule_states
    snapshot["alerts"] = all_alerts if args.mode == "daily" else new_alerts
    snapshot["all_triggered_alerts"] = all_alerts
    snapshot["suppressed_alerts"] = suppressed_alerts
    snapshot["recovered_alerts"] = recovered_alerts

    if not args.dry_run:
        atomic_write_text(out_path, json.dumps(snapshot, ensure_ascii=False, indent=2))
        prune_old_reports(out_dir, slug, int(cfg.get("keep_last_n", 30)))

    health_status = _compute_health_status(all_alerts, errors)
    summary: dict[str, Any] = {
        "status": "alert" if (all_alerts or errors) else "ok",
        "health_status": health_status,
        "mode": args.mode,
        "dry_run": args.dry_run,
        "generated_at": now_dt.isoformat(),
        "window": f"{start_date} ~ {end_date}",
        "active_alert_count": len(all_alerts),
        "new_alert_count": len(all_alerts if args.mode == "daily" else new_alerts),
        "suppressed_alert_count": len(suppressed_alerts),
        "recovered_alert_count": len(recovered_alerts),
        "error_count": len(errors),
        "snapshot_path": None if args.dry_run else str(out_path),
        "alerts": [
            {"rule_id": a["rule_id"], "severity": a["severity"], "title": a["title"], "metric": a["metric"]}
            for a in (all_alerts if args.mode == "daily" else new_alerts)
        ],
        "active_alerts": [
            {"rule_id": a["rule_id"], "severity": a["severity"], "title": a["title"], "metric": a["metric"]}
            for a in all_alerts
        ],
        "recovered_alerts": recovered_alerts,
    }
    if delivery_result is not None:
        summary["notifications"] = delivery_result

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return notify_exit_code


if __name__ == "__main__":
    raise SystemExit(main())
