#!/usr/bin/env python3
"""Unit and regression tests for game-analytics-master collect.py and render_report.py."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import collect  # noqa: E402
import render_report  # noqa: E402

TZ = timezone(timedelta(hours=8))


def base_config() -> dict:
    return {
        "game_name": "TestGame",
        "slug": "testgame",
        "timezone": "Asia/Shanghai",
        "metrics": {
            "load": {"event": "load_done", "prop": "ms", "unit": "ms", "label": "Load Done"},
            "session": {"event": "session", "prop": "sec", "unit": "s", "label": "Session"},
            "build_dimension": "build_id",
        },
        "tapdb": {
            "custom_events": ["launch", "load_done", "stage_pass"],
            "build_compare_events": ["launch", "load_done"],
        },
        "rules": {
            "today_checkpoints": [{"hour": 12, "metric": "launch", "min_count": 40, "label": "Noon floor"}],
            "hourly_drop_metric": "launch",
            "today_login_drop_vs_7d_pct": 50.0,
            "today_login_drop_min_hour": 14,
            "today_login_drop_min_prior_days": 2,
            "today_login_drop_min_baseline": 20,
            "store_fail_max": 0,
            "d1_retention_min_pct": 5.0,
            "d1_retention_drop_vs_7d_pct": 30.0,
            "retention_drop_min_baseline_days": 2,
            "retention_min_new_devices": 30,
            "start_rate_min_pct": 85.0,
            "start_rate_min_devices": 30,
            "brutal_segment_pass_rate_min_pct": 60.0,
            "brutal_segment_p0_max_pct": 35.0,
            "brutal_segment_min_sample": 20,
            "brutal_segment_min_devices": 5,
            "high_fail_mode_max_pct": 70.0,
            "high_fail_mode_min_sample": 15,
            "high_fail_mode_min_devices": 5,
            "load_median_ms_max": 10000,
            "load_done_min_sample": 20,
            "build_regression_pp": 10.0,
            "build_regression_min_sample": 30,
            "negative_review_hours": 48,
            "cooldown_hours_by_severity": {"P0": 6, "P1": 12, "P2": 24},
            "degradation_retrigger_pct": 20.0,
        },
    }


def minimal_snapshot(mode: str = "alert") -> dict:
    return {
        "meta": {
            "game_name": "TestGame",
            "slug": "testgame",
            "timezone": "Asia/Shanghai",
            "mode": mode,
            "generated_at": "2026-12-16T15:00:00+08:00",
            "start_date": "2026-12-10",
            "end_date": "2026-12-16",
            "today_date": "2026-12-16",
            "collection_status": {},
            "config_view": {
                "segment_title": "Tutorial",
                "segment_pass_threshold_pct": 60,
                "mode_fail_title": "Drop",
                "milestone_prefix": "M:",
                "economy_prefix": "B:",
                "build_dimension": "build_id",
                "build_compare_events": ["launch", "load_done"],
                "load_event": "load_done",
                "load_unit": "ms",
                "session_event": "session",
                "session_unit": "s",
                "session_label": "Session",
            },
            "code_context": {
                "ref": "origin/main",
                "ref_resolved": True,
                "commit": "abc1234",
                "verified_refs": ["src/game/defs.ts"],
                "missing_refs": [],
                "ref_line_counts": {"src/game/defs.ts": 900},
            },
        },
        "collection_status": {},
        "tapdb": {
            "bury_window": {"detail": [{"eventName": "launch", "receive": 100, "store": 100, "storeFail": 0, "storeMistake": 0}]},
            "bury_today": {"detail": [{"eventName": "launch", "receive": 50, "store": 50, "storeFail": 0, "storeMistake": 0}]},
            "active": [{"date": "2026-12-15", "dau": 100, "dau_new": 80, "wau": 100, "mau": 100}],
            "retention": [{"date": "2026-12-14", "newDevice": 100, "DR1_rate": 0.08}],
            "funnel": [{"event": "launch", "label": "Launch", "devices": 100, "pct_of_top": 100.0, "pct_of_prev": 100.0, "ci95_of_top": [96.3, 100.0]}],
            "sub_funnels": [],
            "hourly_launch": {},
            "segments": [],
            "mode_fail_summary": {},
            "mode_fail_reasons": [],
            "economy_breakdown": [],
            "milestones": [],
            "durations": {},
            "builds": [],
        },
        "taptap_cli": {
            "metrics": {
                "mini_device": {"series": [{"timestamp": "2026-12-15", "values": {"active_device_num": 100, "new_active_device_num": 80}}], "summary": {"active_device_num": 100, "new_active_device_num": 80}},
                "mini_ret": {"series": [{"timestamp": "2026-12-14", "values": {"ret_new_active_device_rate_a1d": 8.0}}], "summary": {"ret_new_active_device_rate_a1d": 8.0}},
                "mini_conversion": {"series": [{"timestamp": "2026-12-15", "values": {"mini_app_start_rate": 90}}], "summary": {"mini_app_start_rate": 90}},
                "mini_duration": {"series": [], "summary": {"spend_duration_min_avg": 10}},
            },
            "reviews": [],
        },
        "errors": [],
    }


class AnalyticsMasterTests(unittest.TestCase):
    def test_wilson_ci_and_strict_number_parsing(self) -> None:
        self.assertEqual(collect.wilson_ci(0, 0), (None, None))
        self.assertEqual(collect.wilson_ci(12, 10), (None, None))
        self.assertEqual(collect.wilson_ci(-1, 10), (None, None))
        lo, hi = collect.wilson_ci(9, 105)
        self.assertAlmostEqual(lo, 4.6, places=1)
        self.assertAlmostEqual(hi, 15.5, places=1)
        self.assertIsNone(collect.to_num_strict("not-a-number"))
        self.assertIsNone(collect.to_num_strict(""))
        self.assertEqual(collect.to_num_strict("0"), 0.0)

    def test_same_hour_completed_hours_only_and_ast_ua_check(self) -> None:
        cfg = base_config()
        snap = minimal_snapshot(mode="alert")
        # At 15:01, partial hour 15 must be excluded (hours 0..14 summed: prior=40 vs today=40 -> healthy)
        snap["tapdb"]["hourly_launch"] = {
            "2026-12-14": {"9": 20, "10": 20, "15": 60},
            "2026-12-15": {"9": 20, "10": 20, "15": 60},
            "2026-12-16": {"9": 20, "10": 20, "15": 0},
        }
        now_dt = datetime(2026, 12, 16, 15, 1, tzinfo=TZ)
        res_ok = collect.evaluate_rules_detailed(snap, cfg, now_dt, ua_patch_ok=True)
        self.assertEqual(res_ok["rule_states"]["today_same_hour_login_drop"], "HEALTHY")

        # Today drop in completed hours 0..14 (today=10 vs baseline avg=40 -> 75% drop) fires even after JSON string round-trip
        snap2 = json.loads(json.dumps(snap))
        snap2["tapdb"]["hourly_launch"]["2026-12-16"] = {"9": 5, "10": 5, "15": 0}
        res_fire = collect.evaluate_rules_detailed(snap2, cfg, now_dt, ua_patch_ok=True)
        self.assertEqual(res_fire["rule_states"]["today_same_hour_login_drop"], "FIRING")

        # AST UA check ignores comment-only fake User-Agent
        with tempfile.TemporaryDirectory() as tmp:
            qpy = Path(tmp) / "query.py"
            qpy.write_text("def evtapi_post():\n    # User-Agent comment only\n    return {}\n", encoding="utf-8")
            self.assertFalse(collect.check_tapdb_ua_patch(qpy))
            qpy.write_text("def evtapi_post():\n    hdr = {'User-Agent': 'x'}\n    return hdr\n", encoding="utf-8")
            self.assertTrue(collect.check_tapdb_ua_patch(qpy))

    def test_min_sample_guards_and_missing_denominator_unknown(self) -> None:
        cfg = base_config()
        snap = minimal_snapshot(mode="daily")
        snap["tapdb"]["durations"]["load_done"] = {"devices": 5, "samples": 5, "median": 30000.0, "median_ms": 30000.0, "avg_ms": 30000.0, "min": 10000.0}
        snap["taptap_cli"]["metrics"]["mini_device"]["series"][0]["values"]["active_device_num"] = 10
        snap["taptap_cli"]["metrics"]["mini_conversion"]["series"][0]["values"]["mini_app_start_rate"] = 50
        snap["tapdb"]["retention"][0]["newDevice"] = 10
        snap["tapdb"]["retention"][0]["DR1_rate"] = 0.01
        res = collect.evaluate_rules_detailed(snap, cfg, datetime(2026, 12, 16, 8, 0, tzinfo=TZ), ua_patch_ok=True)
        self.assertEqual(res["alerts"], [])

        # Missing denominator in TapTap must evaluate UNKNOWN rather than bypassing min-sample guard
        snap_missing = minimal_snapshot(mode="daily")
        snap_missing["taptap_cli"]["metrics"]["mini_device"]["series"] = []
        snap_missing["taptap_cli"]["metrics"]["mini_conversion"]["series"][0]["values"]["mini_app_start_rate"] = 0
        res2 = collect.evaluate_rules_detailed(snap_missing, cfg, datetime(2026, 12, 16, 8, 0, tzinfo=TZ), ua_patch_ok=True)
        self.assertEqual(res2["rule_states"]["start_rate_low"], "UNKNOWN")
        self.assertEqual(res2["rule_states"]["d1_retention_floor"], "UNKNOWN")

    def test_true_zero_retention_and_start_rate_trigger_alerts(self) -> None:
        cfg = base_config()
        snap = minimal_snapshot(mode="daily")
        # 6 prior baseline days at 10% + latest settled 2026-12-14 at 0% (n=100) + start_rate=0% (n=100)
        snap["taptap_cli"]["metrics"]["mini_device"]["series"] = [
            {"timestamp": f"2026-12-{d:02d}", "values": {"active_device_num": 100, "new_active_device_num": 100}}
            for d in range(8, 16)
        ]
        snap["taptap_cli"]["metrics"]["mini_ret"]["series"] = [
            {"timestamp": f"2026-12-{d:02d}", "values": {"ret_new_active_device_rate_a1d": 10.0 if d < 14 else 0.0}}
            for d in range(8, 15)
        ]
        snap["taptap_cli"]["metrics"]["mini_conversion"]["series"] = [
            {"timestamp": "2026-12-14", "values": {"mini_app_start_rate": 90}},
            {"timestamp": "2026-12-15", "values": {"mini_app_start_rate": 0}},
        ]
        now_dt = datetime(2026, 12, 16, 8, 0, tzinfo=TZ)
        res = collect.evaluate_rules_detailed(snap, cfg, now_dt, ua_patch_ok=True)
        ids = {a["rule_id"] for a in res["alerts"]}
        self.assertIn("d1_retention_floor", ids)
        self.assertIn("start_rate_low", ids)

        # Baseline must exclude the latest day: 6 days at 10% vs latest 7% = 30.0% drop -> triggers P1 d1_retention_drop
        snap["taptap_cli"]["metrics"]["mini_ret"]["series"][-1]["values"]["ret_new_active_device_rate_a1d"] = 7.0
        res2 = collect.evaluate_rules_detailed(snap, cfg, now_dt, ua_patch_ok=True)
        ids2 = {a["rule_id"] for a in res2["alerts"]}
        self.assertIn("d1_retention_drop", ids2)

    def test_cooldown_escalation_unknown_no_false_recovery_and_corrupt_state(self) -> None:
        cfg = base_config()
        rules = cfg["rules"]
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            t0 = datetime(2026, 12, 16, 13, 0, tzinfo=TZ)

            # 1. P1 triggers
            a_p1 = [{"rule_id": "brutal_segment_4", "severity": "P1", "title": "Seg4", "metric": "36%", "numeric_value": 36.0, "worse_direction": "lower"}]
            new1, sup1, rec1 = collect.apply_cooldown(a_p1, "alert", state_path, rules, t0, no_cooldown=False, rule_states={"brutal_segment_4": "FIRING"})
            self.assertEqual(len(new1), 1)
            self.assertEqual(len(sup1), 0)

            # 2. P1 -> P0 escalation 5m later (< 20% numeric diff: 36 -> 34 = 5.56%) MUST penetrate cooldown!
            t1 = t0 + timedelta(minutes=5)
            a_p0 = [{"rule_id": "brutal_segment_4", "severity": "P0", "title": "Seg4", "metric": "34%", "numeric_value": 34.0, "worse_direction": "lower"}]
            new2, sup2, rec2 = collect.apply_cooldown(a_p0, "alert", state_path, rules, t1, no_cooldown=False, rule_states={"brutal_segment_4": "FIRING"})
            self.assertEqual(len(new2), 1)
            self.assertTrue(new2[0].get("retriggered_by_escalation"))

            # 3. API timeout -> rule_state is UNKNOWN -> NO false recovery notification!
            t2 = t0 + timedelta(minutes=10)
            new3, sup3, rec3 = collect.apply_cooldown([], "alert", state_path, rules, t2, no_cooldown=False, rule_states={"brutal_segment_4": "UNKNOWN"})
            self.assertEqual(rec3, [])

            # 4. Genuine HEALTHY -> emits recovery
            t3 = t0 + timedelta(minutes=15)
            new4, sup4, rec4 = collect.apply_cooldown([], "alert", state_path, rules, t3, no_cooldown=False, rule_states={"brutal_segment_4": "HEALTHY"})
            self.assertEqual(len(rec4), 1)
            self.assertEqual(rec4[0]["rule_id"], "brutal_segment_4")

            # 5. bury_today error does NOT emit zero checkpoint false P0
            snap_err = minimal_snapshot(mode="alert")
            snap_err["tapdb"]["bury_today"] = {}
            snap_err["collection_status"]["tapdb.bury_today"] = "error"
            res_err = collect.evaluate_rules_detailed(snap_err, cfg, t0, ua_patch_ok=True)
            self.assertEqual(res_err["rule_states"]["today_checkpoint_launch_12"], "UNKNOWN")

            # 6. Corrupt state JSON isolates backup and emits state_file_corrupt
            state_path.write_text("{broken json", encoding="utf-8")
            new_c, _, _ = collect.apply_cooldown([], "alert", state_path, rules, t3, no_cooldown=False, rule_states={})
            self.assertTrue(any(a["rule_id"] == "state_file_corrupt" for a in new_c))
            self.assertTrue(list(Path(tmp).glob("state.json.corrupt.*")))

    def test_notify_delivery_separation_and_webhook_biz_error(self) -> None:
        cfg = base_config()
        cfg["notify"] = {"webhook_url": "https://example.com/hook", "grok_bot_target": ""}
        with tempfile.TemporaryDirectory() as tmp:
            cfg["output_dir"] = tmp
            snap = minimal_snapshot(mode="alert")
            snap["tapdb"]["bury_today"]["detail"][0]["receive"] = 10  # triggers P0 checkpoint at 13:00

            with (
                mock.patch.object(collect, "collect_tapdb", return_value=snap["tapdb"]),
                mock.patch.object(collect, "collect_taptap_cli", return_value=snap["taptap_cli"]),
                mock.patch.object(collect, "check_tapdb_ua_patch", return_value=True),
                mock.patch.object(collect, "resolve_code_context", return_value=snap["meta"]["code_context"]),
            ):
                # 1. Run WITHOUT --notify: must NOT pollute last_delivered
                cfg_path = Path(tmp) / "cfg.json"
                cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
                state_path = Path(tmp) / "testgame-alert-state.json"
                sys.argv = ["collect.py", "--config", str(cfg_path), "--mode", "alert", "--now", "2026-12-16T13:00:00+08:00"]
                rc1 = collect.main()
                self.assertEqual(rc1, 0)
                st1 = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(st1["last_delivered"], {})
                self.assertIn("today_checkpoint_launch_12", st1["last_observed"])

                # 2. Run WITH --notify when webhook returns HTTP 200 but business errcode=9999 -> rc=2 & pending queued, last_delivered unchanged!
                fake_resp = mock.MagicMock()
                fake_resp.status = 200
                fake_resp.read.return_value = b'{"errcode": 9999, "errmsg": "bad token"}'
                fake_resp.__enter__.return_value = fake_resp
                with mock.patch("urllib.request.urlopen", return_value=fake_resp):
                    sys.argv = ["collect.py", "--config", str(cfg_path), "--mode", "alert", "--notify", "--now", "2026-12-16T13:05:00+08:00"]
                    rc2 = collect.main()
                    self.assertEqual(rc2, 2)
                st2 = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(st2["last_delivered"], {})
                self.assertTrue(len(st2["pending_notifications"]) >= 1)

                # 3. Webhook succeeds -> last_delivered committed & pending cleared
                fake_ok = mock.MagicMock()
                fake_ok.status = 200
                fake_ok.read.return_value = b'{"code": 0, "msg": "success"}'
                fake_ok.__enter__.return_value = fake_ok
                with mock.patch("urllib.request.urlopen", return_value=fake_ok):
                    sys.argv = ["collect.py", "--config", str(cfg_path), "--mode", "alert", "--notify", "--now", "2026-12-16T13:10:00+08:00"]
                    rc3 = collect.main()
                    self.assertEqual(rc3, 0)
                st3 = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertIn("today_checkpoint_launch_12", st3["last_delivered"])
                self.assertEqual(st3["pending_notifications"], [])

    def test_concurrent_state_file_lock(self) -> None:
        cfg = base_config()
        rules = cfg["rules"]
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            t0 = datetime(2026, 12, 16, 14, 0, tzinfo=TZ)
            results: list[int] = []
            lock = threading.Lock()

            def worker(idx: int) -> None:
                alerts = [{"rule_id": f"rule_{idx}", "severity": "P0", "title": f"R{idx}", "metric": "1", "numeric_value": 1.0, "worse_direction": "higher"}]
                new_a, _, _ = collect.apply_cooldown(alerts, "alert", state_path, rules, t0, no_cooldown=False, rule_states={f"rule_{idx}": "FIRING"})
                with lock:
                    results.append(len(new_a))

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(sum(results), 6)
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(len(saved["last_observed"]), 6)

    def test_build_regression_recency_not_traffic_volume(self) -> None:
        cfg = base_config()
        snap = minimal_snapshot(mode="daily")
        # Old build has 1000 traffic (90%), new build has 100 traffic (60%) -> must detect -30.0pp regression!
        snap["tapdb"]["builds"] = [
            {"build_id": "v1_old", "launch": 1000, "load_done": 900, "load_done_rate": 90.0, "load_done_rate_raw": 90.0, "first_seen_date": "2026-12-10", "last_seen_date": "2026-12-14"},
            {"build_id": "v2_new", "launch": 100, "load_done": 60, "load_done_rate": 60.0, "load_done_rate_raw": 60.0, "first_seen_date": "2026-12-15", "last_seen_date": "2026-12-15"},
        ]
        res = collect.evaluate_rules_detailed(snap, cfg, datetime(2026, 12, 16, 8, 0, tzinfo=TZ), ua_patch_ok=True)
        self.assertEqual(res["rule_states"]["build_regression_load_done"], "FIRING")
        bld_alert = [a for a in res["alerts"] if a["rule_id"] == "build_regression_load_done"][0]
        self.assertIn("v2_new", bld_alert["title"])
        self.assertIn("30.0pp", bld_alert["title"])

        # Ambiguous identical dates without explicit order -> UNKNOWN (never sorted by traffic)
        snap["tapdb"]["builds"][0]["last_seen_date"] = "2026-12-15"
        snap["tapdb"]["builds"][1]["first_seen_date"] = "2026-12-10"
        res2 = collect.evaluate_rules_detailed(snap, cfg, datetime(2026, 12, 16, 8, 0, tzinfo=TZ), ua_patch_ok=True)
        self.assertEqual(res2["rule_states"]["build_regression_load_done"], "UNKNOWN")

    def test_funnel_contract_missing_event_and_short_step_array(self) -> None:
        cfg = base_config()
        cfg["tapdb"]["funnel_events"] = ["launch", "load_done", "tutorial_done", "purchase"]
        errors: list[dict[str, str]] = []
        status_map: dict[str, str] = {}

        # Fake responses: metadata missing "load_done" -> must record error and NOT drop middle step
        def fake_call(subcmd, extra_args, label):
            if subcmd == "list_events":
                return {"return_code": 0, "data": [
                    {"eventName": "launch", "eventId": 1, "eventDesc": "Launch"},
                    {"eventName": "tutorial_done", "eventId": 2, "eventDesc": "Tutorial Done"},
                    {"eventName": "purchase", "eventId": 3, "eventDesc": "Purchase"},
                ]}
            if subcmd == "list_props":
                return {"return_code": 0, "data": []}
            return {"return_code": 0, "data": {}}

        with mock.patch.object(collect.TapdbClient, "call", side_effect=lambda self, s, e, l=None: fake_call(s, e, l) if isinstance(s, str) else None):
            pass
        # Patch TapdbClient.call properly on class
        with mock.patch.object(collect.TapdbClient, "call", autospec=True, side_effect=lambda self, subcmd, extra_args, label: fake_call(subcmd, extra_args, label)):
            tdb = collect.collect_tapdb(cfg | {"tapdb": {**cfg["tapdb"], "project_id": 1}}, "2026-12-10", "2026-12-15", "2026-12-16", "daily", errors, status_map, datetime(2026, 12, 16, 8, 0, tzinfo=TZ))
        self.assertEqual(tdb["funnel"], [])
        self.assertEqual(tdb["funnel_contract"]["status"], "error")
        self.assertTrue(any("missing required funnel events: load_done" in e["error"] for e in errors))

        # Incomplete step array from TapDB -> abort with error, no fake zero padding
        errors2: list[dict[str, str]] = []
        status_map2: dict[str, str] = {}
        def fake_call2(self, subcmd, extra_args, label):
            if subcmd == "list_events":
                return {"return_code": 0, "data": [
                    {"eventName": "launch", "eventId": 1},
                    {"eventName": "load_done", "eventId": 2},
                    {"eventName": "tutorial_done", "eventId": 3},
                    {"eventName": "purchase", "eventId": 4},
                ]}
            if subcmd == "list_props":
                return {"return_code": 0, "data": []}
            if subcmd == "event_analysis" and label == "funnel":
                return {"return_code": 0, "data": {"x": ["2026-12-15"], "y": [{"总计": {"step": [100, 80], "step_date": [[100, 80]]}}]}}
            return {"return_code": 0, "data": {}}

        with mock.patch.object(collect.TapdbClient, "call", autospec=True, side_effect=fake_call2):
            tdb2 = collect.collect_tapdb(cfg | {"tapdb": {**cfg["tapdb"], "project_id": 1}}, "2026-12-10", "2026-12-15", "2026-12-16", "daily", errors2, status_map2, datetime(2026, 12, 16, 8, 0, tzinfo=TZ))
        self.assertEqual(tdb2["funnel"], [])
        self.assertEqual(tdb2["funnel_contract"]["status"], "error")
        self.assertTrue(any("mismatch" in e["error"] for e in errors2))

    def test_run_cmd_retries_429_json_and_stops_on_invalid_args(self) -> None:
        resp_429 = mock.MagicMock(returncode=0, stdout='{"error": true, "message": "HTTP 429 too many requests"}', stderr="")
        resp_ok = mock.MagicMock(returncode=0, stdout='{"return_code": 0, "data": []}', stderr="")
        with mock.patch("subprocess.run", side_effect=[resp_429, resp_ok]) as mrun:
            rc, data, _ = collect.run_cmd(["echo", "test"], retries=3, backoff_base=0.0)
        self.assertEqual(rc, 0)
        self.assertEqual(data["return_code"], 0)
        self.assertEqual(mrun.call_count, 2)

        resp_bad = mock.MagicMock(returncode=2, stdout='{"error": true, "code": "invalid_cli_args"}', stderr="")
        with mock.patch("subprocess.run", side_effect=[resp_bad]) as mrun2:
            rc2, _, _ = collect.run_cmd(["echo", "bad"], retries=3, backoff_base=0.0)
        self.assertEqual(rc2, 2)
        self.assertEqual(mrun2.call_count, 1)

    def test_custom_load_seconds_and_days_1_window(self) -> None:
        cfg = base_config()
        cfg["metrics"]["load"] = {"event": "app_ready", "prop": "load_sec", "unit": "s", "label": "App Ready"}
        snap = minimal_snapshot(mode="daily")
        snap["tapdb"]["durations"]["app_ready"] = {"devices": 40, "samples": 40, "median": 12.5, "avg": 15.0, "min": 3.0, "unit": "s"}
        res = collect.evaluate_rules_detailed(snap, cfg, datetime(2026, 12, 16, 8, 0, tzinfo=TZ), ua_patch_ok=True)
        self.assertEqual(res["rule_states"]["slow_load_median"], "FIRING")
        slow = [a for a in res["alerts"] if a["rule_id"] == "slow_load_median"][0]
        self.assertEqual(slow["metric"], "12.5s")

        # --days 1 strictly queries 1 day (start_date == end_date)
        with tempfile.TemporaryDirectory() as tmp:
            cfg["output_dir"] = tmp
            cfg_path = Path(tmp) / "cfg.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            captured = []
            with (
                mock.patch.object(collect, "collect_tapdb", side_effect=lambda c, s, e, t, m, err, st, now: captured.append((s, e)) or snap["tapdb"]),
                mock.patch.object(collect, "collect_taptap_cli", return_value=snap["taptap_cli"]),
                mock.patch.object(collect, "check_tapdb_ua_patch", return_value=True),
                mock.patch.object(collect, "resolve_code_context", return_value=snap["meta"]["code_context"]),
            ):
                sys.argv = ["collect.py", "--config", str(cfg_path), "--mode", "daily", "--days", "1", "--dry-run", "--now", "2026-12-16T08:00:00+08:00"]
                rc = collect.main()
            self.assertEqual(rc, 0)
            self.assertEqual(captured[0], ("2026-12-15", "2026-12-15"))

    def test_render_suppressed_critical_xss_placeholders_and_strict_refs(self) -> None:
        snap = minimal_snapshot("alert")
        p0 = {"rule_id": "slow_load_median", "severity": "P0", "category": "加载", "title": "Slow Load", "evidence": "ev", "metric": "25.9s"}
        snap["alerts"] = []  # All suppressed in alert run
        snap["suppressed_alerts"] = [p0]
        snap["all_triggered_alerts"] = [p0]
        snap["tapdb"]["builds"] = [{"build_id": '<img src=x onerror="alert(9)">', "launch": "<b onmouseover=alert(8)>10</b>", "load_done": "<i>5</i>", "load_done_rate": "<span>50</span>"}]
        snap["taptap_cli"]["reviews"] = [{
            "score": 1,
            "author": '<img src=x onerror="alert(1)">',
            "device": "<script>evil()</script>",
            "played_tips": "1m",
            "contents": "</script><svg onload=alert(2)> __SHARED_HELPERS__",
            "updated_time": 1797170462,
            "has_official_comment": False,
            "url": "javascript:alert(3)",
        }]
        diag = {
            "summary": "<b>Summary</b>",
            "actions": [{"priority": "P0", "title": "Fix", "evidence": "ev", "code_ref": "src/game/defs.ts:10-20, src/game/defs.tsx:999999", "fix": "do", "verify_metric": "ok"}],
        }
        refs = render_report.verify_diagnosis_refs(diag, snap)
        self.assertEqual(refs["verified"], ["src/game/defs.ts"])
        self.assertEqual(refs["unverified"], ["src/game/defs.tsx:999999"])

        with tempfile.TemporaryDirectory() as tmp:
            s_path = Path(tmp) / "snap.json"
            d_path = Path(tmp) / "diag.json"
            s_path.write_text(json.dumps(snap), encoding="utf-8")
            d_path.write_text(json.dumps(diag), encoding="utf-8")

            for fmt in ("offline", "artifact"):
                out_html = Path(tmp) / f"report-{fmt}.html"
                sys.argv = ["render_report.py", "--snapshot", str(s_path), "--diagnosis", str(d_path), "--format", fmt, "--out", str(out_html)]
                rc = render_report.main()
                self.assertEqual(rc, 0)
                text = out_html.read_text(encoding="utf-8")
                self.assertNotIn("<svg onload=alert(2)>", text)
                self.assertNotIn("<img src=x onerror=", text)
                self.assertNotIn("<b onmouseover=alert(8)>", text)
                self.assertIn("all_triggered_alerts", text)
                self.assertIn("safeNum", text)
                self.assertIn("const esc =", text)

            # Explicit missing --diagnosis raises FileNotFoundError
            sys.argv = ["render_report.py", "--snapshot", str(s_path), "--diagnosis", str(Path(tmp) / "nope.json"), "--format", "artifact", "--out", str(Path(tmp) / "x.html")]
            with self.assertRaises(FileNotFoundError):
                render_report.main()

        # Verify _check_webhook_response handles Python bool/int equality traps cleanly
        self.assertEqual(collect._check_webhook_response('{"code": 0}'), (True, ""))
        self.assertEqual(collect._check_webhook_response('{"code": "0"}'), (True, ""))
        self.assertEqual(collect._check_webhook_response('{"code": 1}'), (False, "code=1"))
        self.assertEqual(collect._check_webhook_response('{"code": false}'), (False, "biz_error"))
        self.assertEqual(collect._check_webhook_response('{"code": 1.0}'), (False, "biz_error"))
        self.assertEqual(collect._check_webhook_response('{"code": 9999}'), (False, "code=9999"))
        self.assertEqual(collect._check_webhook_response('{"code": "12345678901"}'), (False, "biz_error"))
        self.assertEqual(collect._check_webhook_response('{"code": "SECRET_MARK"}'), (False, "biz_error"))
        self.assertEqual(collect._check_webhook_response('{"code": {"x": "SECRET_MARK"}}'), (False, "biz_error"))

    def test_redact_strips_ids_reviews_alerts_git_and_diagnosis(self) -> None:
        cfg = base_config()
        snap = minimal_snapshot("alert")
        snap["meta"]["game_name"] = "SecretGameName"
        snap["meta"]["slug"] = "secretgame"
        snap["meta"]["code_context"].update({
            "repo_path": "/private/secret/PATH_MARK",
            "ref": "origin/secret/BRANCH_MARK",
            "error": "fatal: bad ref PATH_MARK",
            "commit_full": "deadbeef1234567890",
            "commit": "deadbeef",
        })
        snap["tapdb"]["project_id"] = 99887766
        snap["taptap_cli"]["dev_id"] = 554433
        snap["taptap_cli"]["app_id"] = 221100
        snap["taptap_cli"]["reviews"] = [{
            "review_id": 77665544,
            "score": 1,
            "author": "RealPlayer99",
            "device": "DEVICE_MARK",
            "played_tips": "10m",
            "contents": "REVIEW_MARK secret text",
            "updated_time": int(datetime(2026, 12, 16, 12, 0, tzinfo=TZ).timestamp()),
            "created_time": int(datetime(2026, 12, 16, 12, 0, tzinfo=TZ).timestamp()),
            "has_official_comment": False,
            "url": "https://www.taptap.cn/review/77665544",
        }]
        # Generate real negative review alert so snippets propagate into alerts & suppressed/all_triggered lists
        now_dt = datetime(2026, 12, 16, 15, 0, tzinfo=TZ)
        eval_res = collect.evaluate_rules_detailed(snap, cfg, now_dt, ua_patch_ok=True)
        snap["alerts"] = eval_res["alerts"]
        snap["all_triggered_alerts"] = eval_res["alerts"]
        snap["suppressed_alerts"] = eval_res["alerts"]
        snap["recovered_alerts"] = [{"rule_id": "recent_negative_reviews", "title": "REVIEW_MARK recovered", "evidence": "DEVICE_MARK REVIEW_MARK"}]
        diag = {
            "summary": "Public TEXT_MARK summary",
            "actions": [{"priority": "P0", "title": "Fix TEXT_MARK", "evidence": "ev TEXT_MARK", "code_ref": "src/game/defs.ts:10-20", "fix": "do TEXT_MARK", "verify_metric": "ok"}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            s_path = Path(tmp) / "snap.json"
            d_path = Path(tmp) / "diag.json"
            s_path.write_text(json.dumps(snap), encoding="utf-8")
            d_path.write_text(json.dumps(diag), encoding="utf-8")
            for fmt in ("offline", "artifact"):
                out_html = Path(tmp) / f"redacted-{fmt}.html"
                sys.argv = ["render_report.py", "--snapshot", str(s_path), "--diagnosis", str(d_path), "--format", fmt, "--redact", "--out", str(out_html)]
                self.assertEqual(render_report.main(), 0)
                html_out = out_html.read_text(encoding="utf-8")
                for forbidden in (
                    "SecretGameName", "secretgame", "99887766", "554433", "221100",
                    "77665544", "RealPlayer99", "DEVICE_MARK", "REVIEW_MARK",
                    "BRANCH_MARK", "PATH_MARK", "TEXT_MARK", "deadbeef1234567890",
                    "src/game/defs.ts",
                ):
                    self.assertNotIn(forbidden, html_out)
                self.assertIn("Redacted Game", html_out)


if __name__ == "__main__":
    unittest.main()
