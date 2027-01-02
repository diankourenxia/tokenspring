#!/usr/bin/env python3
"""
Core automated unit tests for standalone TokenSpring API Hub.
Run: python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ["TOKENSPRING_DISABLE_OS_ALERTS"] = "1"

import agent_quotas
import alerts
import analytics_engine
import anthropic_adapter
import balance_checker
import cdp_claim_engine
import cli_bridge
import daily_review
import discovery_engine
import gateway_engine
import mcp_server
import model_quality
import pool_store
import radar_bridge
import scheduler
import sniffer_engine


class TokenSpringCoreTests(unittest.TestCase):
    def test_key_prefix_detection_2026_formats(self) -> None:
        self.assertEqual(balance_checker.detect_provider_from_key("sk-or-v1-" + "abc12345678901234567890"), "openrouter")
        self.assertEqual(balance_checker.detect_provider_from_key("sk-ws-" + "abc.def_12345678901234567890"), "dashscope")
        self.assertEqual(balance_checker.detect_provider_from_key("pk-" + "abcdefghijklmnopqrstuvwxyz123456"), "siliconflow")
        self.assertEqual(balance_checker.detect_provider_from_key("gsk_" + "1234567890abcdefghijklmnopqrstuv"), "groq")
        self.assertEqual(balance_checker.detect_provider_from_key("ms-" + "17712345-abcd-ef01-2345-6789abcdef01"), "modelscope")
        self.assertEqual(balance_checker.detect_provider_from_key("nvapi-" + "1234567890abcdef1234567890abcdef"), "nvidia-nim")
        self.assertEqual(balance_checker.detect_provider_from_key("AIza" + "SyD1234567890abcdefghijklmnopqrstu"), "gemini")
        self.assertEqual(balance_checker.detect_provider_from_key("ark-" + "12345678-1234-1234-1234-1234567890ab"), "volcengine-ark")
        self.assertEqual(balance_checker.detect_provider_from_key("rc_live_" + "abcdef1234567890abcdef1234567890"), "runcrate")
        self.assertEqual(balance_checker.detect_provider_from_key("rc-" + "abcdef1234567890abcdef1234567890abcdef1234567890"), "amd-token-factory")
        self.assertEqual(balance_checker.detect_provider_from_key("vaaya_" + "abcdef1234567890abcdef1234567890"), "vaaya")
        self.assertEqual(balance_checker.detect_provider_from_key("vck_" + "abcdef1234567890abcdef1234567890"), "vercel-ai-gateway")
        self.assertEqual(balance_checker.detect_provider_from_key("mstrl_" + "abcdef1234567890abcdef1234567890"), "mistral")
        self.assertEqual(balance_checker.detect_provider_from_key("cfut_" + "abcdef1234567890abcdef1234567890"), "cloudflare-workers-ai")
        self.assertEqual(balance_checker.detect_provider_from_key("rl_" + "abcdef1234567890abcdef1234567890"), "inferaft")
        self.assertEqual(balance_checker.detect_provider_from_key("ak_" + "abcdef1234567890abcdef1234567890"), "longcat")
        self.assertEqual(balance_checker.detect_provider_from_key("ifu_" + "abcdef1234567890abcdef1234567890"), "inferall")
        self.assertEqual(balance_checker.detect_provider_from_key("sk-bl-" + "abcdef1234567890abcdef1234567890"), "bazaarlink")
        self.assertEqual(balance_checker.detect_provider_from_key("sk-orca-" + "abcdef1234567890abcdef1234567890"), "orcarouter")
        self.assertEqual(balance_checker.detect_provider_from_key("op-" + "ABCDEF12345678901234"), "opper")
        self.assertEqual(balance_checker.detect_provider_from_key("st_" + "abcdef1234567890abcdef1234567890"), "supertoken")
        self.assertEqual(balance_checker.detect_provider_from_key("331a0d1234567890abcdef1234567890.AbCdEf12345"), "zhipu")

    def test_secret_masking_never_exposes_plaintext(self) -> None:
        raw = "sk-or-v1-" + "supersecretkeyvalue1234567890"
        masked = pool_store.mask_secret(raw)
        self.assertNotIn("supersecret", masked)
        self.assertIn("••••", masked)
        self.assertTrue(masked.startswith("sk-or"))
        self.assertTrue(masked.endswith("7890"))

    def test_recipes_source_of_truth_and_extension_sync(self) -> None:
        src = json.loads((ROOT / "recipes" / "providers.json").read_text(encoding="utf-8"))
        ext = json.loads((ROOT / "chrome-extension" / "recipes.json").read_text(encoding="utf-8"))
        skill = json.loads((ROOT / "skill" / "tokenspring-key-claim" / "references" / "providers.json").read_text(encoding="utf-8"))
        self.assertEqual(src, ext)
        self.assertEqual(src, skill)
        pids = [p["providerId"] for p in src["providers"]]
        self.assertEqual(len(pids), len(set(pids)))
        for req_pid in ("siliconflow", "modelscope", "dashscope", "volcengine-ark", "tencent-tokenhub", "groq", "openrouter"):
            self.assertIn(req_pid, pids)

    def test_cdp_engine_loads_standalone_recipes(self) -> None:
        recipes = cdp_claim_engine.load_recipes()
        self.assertGreaterEqual(len(recipes), 12)
        self.assertTrue(any(r.get("providerId") == "tencent-tokenhub" for r in recipes))

    def test_builtin_presets_and_cn_direct_hosts(self) -> None:
        for pid in ("openrouter", "gemini", "zhipu", "siliconflow", "dashscope", "volcengine-ark", "tencent-tokenhub", "groq", "modelscope"):
            self.assertIn(pid, pool_store.PRESET_BY_ID)
        # Paid-only providers must explicitly mark freeTier=False so auto:free never spends paid balance
        self.assertIs(pool_store.PRESET_BY_ID["deepseek"].get("freeTier"), False)
        self.assertIs(pool_store.PRESET_BY_ID["moonshot"].get("freeTier"), False)
        self.assertIn("tencentmaas.com", gateway_engine.DIRECT_CN_HOSTS)

    def test_auto_free_excludes_paid_only_providers(self) -> None:
        self.assertTrue(gateway_engine._is_paid_only_provider("deepseek"))
        self.assertTrue(gateway_engine._is_paid_only_provider("moonshot"))
        self.assertTrue(gateway_engine._is_paid_only_provider("runcrate"))
        self.assertTrue(gateway_engine._is_paid_only_provider("mistral"))
        self.assertFalse(gateway_engine._is_paid_only_provider("tencent-tokenhub"))
        self.assertFalse(gateway_engine._is_paid_only_provider("siliconflow"))
        self.assertFalse(gateway_engine._is_paid_only_provider("groq"))

    def test_sanitize_account_strips_api_key(self) -> None:
        acc = pool_store._normalize_account({
            "providerId": "groq",
            "apiKey": "gsk_" + "supersecretvalue1234567890abcdef",
        })
        ui = pool_store.sanitize_account_for_ui(acc)
        self.assertNotIn("apiKey", ui)
        self.assertTrue(ui["hasKey"])
        self.assertNotIn("supersecret", json.dumps(ui))

    def test_custom_provider_dropin_loader(self) -> None:
        orig_dir = pool_store.CUSTOM_PROVIDERS_DIR
        try:
            with tempfile.TemporaryDirectory() as td:
                p = Path(td)
                (p / "test_chan.json").write_text(
                    json.dumps({
                        "providerId": "unit-test-channel",
                        "name": "Unit Test Channel",
                        "baseUrl": "https://unit.example.com/v1",
                        "defaultModel": "unit-flash",
                        "freeModels": ["unit-flash"],
                        "freeTier": True,
                    }),
                    encoding="utf-8",
                )
                pool_store.CUSTOM_PROVIDERS_DIR = p
                pool_store._load_custom_provider_presets()
                found = [x for x in pool_store.PROVIDER_PRESETS if x["providerId"] == "unit-test-channel"]
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0]["baseUrl"], "https://unit.example.com/v1")
                # Clean up mutated list
                pool_store.PROVIDER_PRESETS[:] = [x for x in pool_store.PROVIDER_PRESETS if x["providerId"] != "unit-test-channel"]
        finally:
            pool_store.CUSTOM_PROVIDERS_DIR = orig_dir

    def test_classify_probe_error_and_exponential_backoff(self) -> None:
        ms = balance_checker.classify_probe_error(
            403,
            "HTTP 403: For account security, please complete your profile via email verification",
            "modelscope",
        )
        self.assertEqual(ms["category"], "account_verification")
        self.assertTrue(ms["isHardFailure"])
        self.assertIn("modelscope.cn", ms["actionUrl"])

        hf = balance_checker.classify_probe_error(402, "HTTP 402: Purchase pre-paid credits", "huggingface")
        self.assertEqual(hf["category"], "quota_exhausted")
        self.assertTrue(hf["isHardFailure"])

        rl = balance_checker.classify_probe_error(429, "HTTP 429: Free usage limit reached", "opencode-zen")
        self.assertEqual(rl["category"], "quota_limit_429")
        self.assertFalse(rl["isHardFailure"])

        now = time.time()
        t1 = balance_checker._compute_next_patrol_at(402, "HTTP 402", 1, "huggingface") - now
        t2 = balance_checker._compute_next_patrol_at(402, "HTTP 402", 2, "huggingface") - now
        t8 = balance_checker._compute_next_patrol_at(402, "HTTP 402", 8, "huggingface") - now
        self.assertGreater(t2, t1)
        self.assertLessEqual(t8, 86405)

    def test_alerts_deduplication_and_acknowledge(self) -> None:
        orig_data = pool_store.DATA_DIR
        orig_settings = pool_store.SETTINGS_PATH
        try:
            with tempfile.TemporaryDirectory() as td:
                pool_store.DATA_DIR = Path(td)
                pool_store.SETTINGS_PATH = Path(td) / "settings.json"
                r1 = alerts.emit_alert("test:down", level="error", title="通道异常", message="402 耗尽", cooldown_sec=3600)
                r2 = alerts.emit_alert("test:down", level="error", title="通道异常", message="402 耗尽", cooldown_sec=3600)
                self.assertFalse(r1["suppressed"])
                self.assertTrue(r2["suppressed"])

                unread = alerts.list_alerts(unread_only=True)
                self.assertEqual(len(unread), 1)
                alerts.acknowledge_alerts([unread[0]["id"]])
                self.assertEqual(len(alerts.list_alerts(unread_only=True)), 0)

                alerts.clear_alert_dedup("test:down")
                r3 = alerts.emit_alert("test:down", level="error", title="通道再次异常", message="402", cooldown_sec=3600)
                self.assertFalse(r3["suppressed"])
        finally:
            pool_store.DATA_DIR = orig_data
            pool_store.SETTINGS_PATH = orig_settings

    def test_gateway_passthrough_tools_and_response_format(self) -> None:
        acc = {"baseUrl": "https://api.example.com/v1", "apiKey": "sk-test", "extraHeaders": {}}
        extra = gateway_engine._extract_extra_chat_params({
            "tools": [{"type": "function", "function": {"name": "get_weather", "parameters": {"type": "object"}}}],
            "tool_choice": "auto",
            "response_format": {"type": "json_object"},
            "stop": ["END"],
            "seed": 42,
            "unknown_ignored": "drop_me",
        })
        _, req = gateway_engine._build_upstream_request(
            acc,
            "demo-model",
            [{"role": "user", "content": "hi"}],
            stream=True,
            extra_params=extra,
        )
        body = json.loads(req.data.decode("utf-8"))
        self.assertTrue(body["stream"])
        self.assertEqual(body["tool_choice"], "auto")
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(body["stop"], ["END"])
        self.assertEqual(body["seed"], 42)
        self.assertEqual(body["tools"][0]["function"]["name"], "get_weather")
        self.assertNotIn("unknown_ignored", body)

        txt, _, _, _ = gateway_engine._extract_reply_and_tokens({
            "choices": [{"message": {"content": None, "tool_calls": [{"id": "c1", "function": {"name": "get_weather", "arguments": "{}"}}]}}]
        })
        self.assertIn("get_weather", txt)

    def test_rate_limit_header_parsing_and_fast_tier_routing(self) -> None:
        rl = gateway_engine._parse_rate_limit_headers({
            "Retry-After": "120",
            "X-RateLimit-Remaining-Requests": "0",
            "X-RateLimit-Reset-Requests": "1m30s",
        })
        self.assertEqual(rl["retryAfterSec"], 120)
        self.assertEqual(rl["remainingRequests"], 0)
        self.assertIsNotNone(rl["resetAt"])
        self.assertGreater(rl["resetAt"], time.time() + 60)

        now = time.time()
        fake_pool = {
            "accounts": [
                pool_store._normalize_account({
                    "id": "acc_slow",
                    "providerId": "volcengine-ark",
                    "apiKey": "ark-slow-1234567890123456",
                    "lastStatus": "healthy",
                    "ewmaLatencyMs": 36000,
                    "priority": 95,
                    "inPool": True,
                }),
                pool_store._normalize_account({
                    "id": "acc_fast",
                    "providerId": "siliconflow",
                    "apiKey": "pk-fast-1234567890123456",
                    "lastStatus": "healthy",
                    "ewmaLatencyMs": 280,
                    "priority": 80,
                    "inPool": True,
                }),
                pool_store._normalize_account({
                    "id": "acc_exhausted_rl",
                    "providerId": "zhipu",
                    "apiKey": "0123456789abcdef0123456789abcdef.exhausted",
                    "lastStatus": "healthy",
                    "ewmaLatencyMs": 200,
                    "rateLimitRemainingReq": 0,
                    "rateLimitResetAt": now + 120,
                    "inPool": True,
                }),
            ]
        }
        with (
            mock.patch.object(pool_store, "load_pool_raw", return_value=fake_pool),
            mock.patch.object(pool_store, "load_settings", return_value={"minModelQualityTier": "B", "blockedModelPatterns": []}),
        ):
            cands = gateway_engine._select_candidates("auto:cn-free", strategy="priority_round_robin")
            ids = [c[0]["id"] for c in cands]
            self.assertEqual(ids[0], "acc_fast")
            self.assertEqual(ids[-1], "acc_exhausted_rl")

    def test_paid_fallback_budget_guard_enforcement(self) -> None:
        orig_data, orig_pool, orig_settings = pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH
        try:
            with tempfile.TemporaryDirectory() as td:
                pool_store.DATA_DIR = Path(td)
                pool_store.POOL_PATH = Path(td) / "pool.json"
                pool_store.SETTINGS_PATH = Path(td) / "settings.json"
                pool_store._atomic_write(pool_store.POOL_PATH, {"schemaVersion": 1, "accounts": []})
                pool_store.upsert_account({"providerId": "siliconflow", "apiKey": "pk-free-12345678901234567890", "inPool": True})
                pool_store.upsert_account({"providerId": "deepseek", "apiKey": "sk-paid-12345678901234567890", "inPool": True, "paidFallbackAllowed": True})

                # auto:free must NEVER include paid-only deepseek
                free_cands = gateway_engine._select_candidates("auto:free")
                self.assertEqual([c[0]["providerId"] for c in free_cands], ["siliconflow"])

                # Enable paid fallback within budget -> auto:smart includes deepseek after free
                pool_store.update_settings({"paidFallbackEnabled": True, "dailyPaidBudgetCny": 1.0})
                smart_cands = gateway_engine._select_candidates("auto:smart")
                self.assertEqual([c[0]["providerId"] for c in smart_cands], ["siliconflow", "deepseek"])

                # Exhaust budget -> paid fallback drops out cleanly
                pool_store.record_paid_spend(1_000_000, 2.0)
                guarded_cands = gateway_engine._select_candidates("auto:smart")
                self.assertEqual([c[0]["providerId"] for c in guarded_cands], ["siliconflow"])
        finally:
            pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH = orig_data, orig_pool, orig_settings

    def test_anthropic_messages_request_and_response_translation(self) -> None:
        anth_req = {
            "model": "claude-sonnet-4-20250514",
            "max_tokens": 256,
            "system": [{"type": "text", "text": "You are concise."}],
            "tools": [{"name": "lookup", "description": "Look up item", "input_schema": {"type": "object", "properties": {"q": {"type": "string"}}}}],
            "tool_choice": {"type": "auto"},
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "find apple"}]},
                {"role": "assistant", "content": [{"type": "tool_use", "id": "tu_1", "name": "lookup", "input": {"q": "apple"}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu_1", "content": "found 3"}]},
            ],
        }
        oai_req = anthropic_adapter.anthropic_to_openai_request(anth_req)
        self.assertEqual(oai_req["model"], "auto:agent")
        self.assertEqual(oai_req["messages"][0], {"role": "system", "content": "You are concise."})
        self.assertEqual(oai_req["messages"][2]["tool_calls"][0]["function"]["name"], "lookup")
        self.assertEqual(oai_req["messages"][3], {"role": "tool", "tool_call_id": "tu_1", "content": "found 3"})
        self.assertEqual(oai_req["tools"][0]["function"]["name"], "lookup")

        anth_resp = anthropic_adapter.openai_to_anthropic_response(
            {
                "choices": [{
                    "finish_reason": "stop",  # verify stop_reason upgrades to tool_use when tool_calls present
                    "message": {
                        "content": "Checking...",
                        "tool_calls": [{"id": "call_9", "type": "function", "function": {"name": "lookup", "arguments": '{"q":"pear"}'}}],
                    },
                }],
                "usage": {"prompt_tokens": 12, "completion_tokens": 8},
            },
            "claude-sonnet-4-20250514",
        )
        self.assertEqual(anth_resp["type"], "message")
        self.assertEqual(anth_resp["stop_reason"], "tool_use")
        self.assertEqual(anth_resp["content"][0], {"type": "text", "text": "Checking..."})
        self.assertEqual(anth_resp["content"][1]["type"], "tool_use")
        self.assertEqual(anth_resp["content"][1]["input"], {"q": "pear"})
        self.assertEqual(anth_resp["usage"], {"input_tokens": 12, "output_tokens": 8})

    def test_cli_bridge_ttl_cache(self) -> None:
        cli_bridge.invalidate_cache()
        fake_item = {"id": "mock", "name": "Mock CLI", "kind": "consumer", "installed": True, "authenticated": True, "statusLabel": "ok"}
        with (
            mock.patch.object(cli_bridge, "_check_opencode", return_value=fake_item),
            mock.patch.object(cli_bridge, "_check_claude_code", return_value=fake_item),
            mock.patch.object(cli_bridge, "_check_codex_cli", return_value=fake_item),
            mock.patch.object(cli_bridge, "_check_bailian_cli", return_value=fake_item),
            mock.patch.object(cli_bridge, "_check_volc_cli", return_value=fake_item),
            mock.patch.object(cli_bridge, "_check_thcli", return_value=fake_item),
        ):
            r1 = cli_bridge.get_cli_bridge_status(force=True)
            r2 = cli_bridge.get_cli_bridge_status(force=False)
            self.assertFalse(r1["cached"])
            self.assertTrue(r2["cached"])
            self.assertEqual(len(r2["items"]), 6)
        cli_bridge.invalidate_cache()

    def test_auto_agent_excludes_small_models_and_resolves_aliases(self) -> None:
        orig_data, orig_pool, orig_settings = pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH
        try:
            with tempfile.TemporaryDirectory() as td:
                pool_store.DATA_DIR = Path(td)
                pool_store.POOL_PATH = Path(td) / "pool.json"
                pool_store.SETTINGS_PATH = Path(td) / "settings.json"
                pool_store._atomic_write(pool_store.POOL_PATH, {"schemaVersion": 1, "accounts": []})
                pool_store.upsert_account({"providerId": "siliconflow", "apiKey": "pk-small-12345678901234567890", "inPool": True})
                pool_store.upsert_account({"providerId": "zhipu", "apiKey": "0123456789abcdef0123456789abcdef.smallflash", "inPool": True})
                pool_store.upsert_account({"providerId": "dashscope", "apiKey": "sk-strong-ds-12345678901234567890", "inPool": True})
                pool_store.upsert_account({"providerId": "volcengine-ark", "apiKey": "ark-strong-12345678901234567890", "inPool": True})
                pool_store.upsert_account({"providerId": "deepseek", "apiKey": "sk-paid-ds-12345678901234567890", "inPool": True, "paidFallbackAllowed": True})

                # auto:agent must strictly exclude 7B siliconflow, glm-4-flash zhipu, and paid-only deepseek
                agent_pids = {c[0]["providerId"] for c in gateway_engine._select_candidates("auto:agent")}
                self.assertEqual(agent_pids, {"dashscope", "volcengine-ark"})

                # Foreign model aliases resolve cleanly to auto:agent; owned models stay verbatim
                self.assertEqual(gateway_engine.resolve_model_alias("claude-sonnet-4-20250514"), "auto:agent")
                self.assertEqual(gateway_engine.resolve_model_alias("gpt-5"), "auto:agent")
                self.assertEqual(gateway_engine.resolve_model_alias("o3-mini"), "auto:agent")
                self.assertEqual(gateway_engine.resolve_model_alias("codex-mini-latest"), "auto:agent")
                self.assertEqual(gateway_engine.resolve_model_alias("deepseek-v4.1-flash-1214"), "deepseek-v4.1-flash-1214")

                # Selecting via alias `gpt-5` yields the exact same strong free agent pool
                gpt5_pids = {c[0]["providerId"] for c in gateway_engine._select_candidates("gpt-5")}
                self.assertEqual(gpt5_pids, {"dashscope", "volcengine-ark"})

                # auto:agent-smart adds paid deepseek ONLY when paid fallback is enabled within budget
                pool_store.update_settings({"paidFallbackEnabled": True, "dailyPaidBudgetCny": 5.0})
                smart_pids = [c[0]["providerId"] for c in gateway_engine._select_candidates("auto:agent-smart")]
                self.assertIn("deepseek", smart_pids)
                self.assertEqual(smart_pids[-1], "deepseek")
        finally:
            pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH = orig_data, orig_pool, orig_settings

    def test_non_invasive_cli_wrappers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bdir = Path(td)
            r_claude = cli_bridge.apply_client_integration("claude-code", bin_dir=bdir)
            r_codex = cli_bridge.apply_client_integration("codex", bin_dir=bdir)
            self.assertTrue(r_claude["ok"] and r_claude["nonInvasive"])
            self.assertTrue(r_codex["ok"] and r_codex["nonInvasive"])
            cf = bdir / "claude-free"
            xf = bdir / "codex-free"
            self.assertTrue(cf.is_file() and os.access(cf, os.X_OK))
            self.assertTrue(xf.is_file() and os.access(xf, os.X_OK))
            cf_txt = cf.read_text(encoding="utf-8")
            xf_txt = xf.read_text(encoding="utf-8")
            self.assertIn("ANTHROPIC_BASE_URL=\"http://127.0.0.1:8789\"", cf_txt)
            self.assertIn("auto:agent", cf_txt)
            self.assertIn("OPENAI_BASE_URL=\"http://127.0.0.1:8789/v1\"", xf_txt)
            self.assertIn("auto:agent", xf_txt)

    def test_radar_custom_provider_draft_generation(self) -> None:
        orig_dir = pool_store.CUSTOM_PROVIDERS_DIR
        try:
            with tempfile.TemporaryDirectory() as td:
                pool_store.CUSTOM_PROVIDERS_DIR = Path(td)
                fake_ov = {
                    "ok": True,
                    "providers": [{
                        "id": "demo-radar-llm",
                        "name": "Demo Radar LLM",
                        "region": "海外",
                        "kindLabel": "永久免费",
                        "baseUrl": "https://demo-radar.example.com/v1",
                        "portalUrl": "https://demo-radar.example.com/keys",
                        "sampleModels": ["demo/fast-free"],
                        "quota": "1000 req/day",
                    }],
                }
                with mock.patch.object(radar_bridge, "get_radar_overview", return_value=fake_ov):
                    res = radar_bridge.generate_custom_provider_draft("demo-radar-llm", activate=True)
                self.assertTrue(res["ok"])
                self.assertTrue(Path(res["filePath"]).is_file())
                self.assertIn("demo-radar-llm", pool_store.PRESET_BY_ID)
                pool_store.PROVIDER_PRESETS[:] = [x for x in pool_store.PROVIDER_PRESETS if x["providerId"] != "demo-radar-llm"]
                pool_store.PRESET_BY_ID.pop("demo-radar-llm", None)
        finally:
            pool_store.CUSTOM_PROVIDERS_DIR = orig_dir

    def test_chrome_extension_scheduled_harvest_wired(self) -> None:
        manifest = json.loads((ROOT / "chrome-extension" / "manifest.json").read_text(encoding="utf-8"))
        self.assertIn("alarms", manifest.get("permissions") or [])
        bg = (ROOT / "chrome-extension" / "background.js").read_text(encoding="utf-8")
        self.assertIn("HARVEST_ALARM_NAME", bg)
        self.assertIn("chrome.alarms.onAlarm", bg)

    def test_keyless_anonymous_provider_omits_auth_header(self) -> None:
        acc_anon = {
            "baseUrl": "https://oai.endpoints.kepler.ai.cloud.ovh.net/v1",
            "apiKey": "no-key",
            "extraHeaders": {},
        }
        _, req_anon = gateway_engine._build_upstream_request(
            acc_anon, "DeepSeek-V4.1-Flash-1017", [{"role": "user", "content": "hi"}]
        )
        self.assertIsNone(req_anon.get_header("Authorization"))

        acc_keyed = {
            "baseUrl": "https://api.example.com/v1",
            "apiKey": "sk-test-token",
            "extraHeaders": {},
        }
        _, req_keyed = gateway_engine._build_upstream_request(
            acc_keyed, "demo-model", [{"role": "user", "content": "hi"}]
        )
        self.assertEqual(req_keyed.get_header("Authorization"), "Bearer sk-test-token")
        self.assertEqual(pool_store.mask_secret("no-key"), "免 Key 匿名")
        self.assertEqual(pool_store.mask_secret("keyless"), "免 Key 匿名")

    def test_http_410_eol_triggers_model_unavailable_and_auto_heal(self) -> None:
        diag = balance_checker.classify_probe_error(
            410,
            'HTTP 410: {"status":410,"detail":"The model has reached its end of life"}',
            "nvidia-nim",
        )
        self.assertEqual(diag["category"], "model_unavailable")
        self.assertTrue(diag["isHardFailure"])

        fake_acc = pool_store._normalize_account({
            "id": "acc_eol_test",
            "providerId": "nvidia-nim",
            "apiKey": "nvapi-" + "fake-1234567890abcdef1234567890abcdef",
            "defaultModel": "meta/llama-3.3-70b-instruct",
        })
        healed_probe = {
            "ok": True,
            "accountId": "acc_eol_test",
            "model": "qwen/qwen4-35b-a3b",
            "httpStatus": 200,
            "latencyMs": 1200,
            "reply": "OK",
            "error": "",
        }
        with (
            mock.patch.object(pool_store, "get_account_secret", return_value=fake_acc),
            mock.patch.object(pool_store, "load_pool_raw", return_value={"accounts": [dict(fake_acc)]}),
            mock.patch.object(pool_store, "save_pool_raw"),
            mock.patch.object(gateway_engine, "probe_account", return_value={"ok": False, "httpStatus": 410, "error": "HTTP 410: Gone"}),
            mock.patch.object(balance_checker, "_auto_heal_account_model", return_value=(healed_probe, "qwen/qwen4-35b-a3b")) as m_heal,
            mock.patch.object(alerts, "emit_alert"),
        ):
            res = balance_checker.check_account_balance_and_probe("acc_eol_test", also_probe_chat=True)
            self.assertTrue(res["ok"])
            self.assertEqual(res["healedModel"], "qwen/qwen4-35b-a3b")
            m_heal.assert_called_once_with("acc_eol_test")

    def test_provider_and_explicit_model_routing_selection(self) -> None:
        fake_pool = {
            "accounts": [
                pool_store._normalize_account({
                    "id": "acc_nv",
                    "providerId": "nvidia-nim",
                    "apiKey": "nvapi-" + "fake1234567890abcdef1234567890abcdef",
                    "defaultModel": "qwen/qwen4-35b-a3b",
                    "models": ["qwen/qwen4-35b-a3b", "nvidia/nemotron-3.5-lightning-30b-a3b"],
                    "lastStatus": "healthy",
                    "inPool": True,
                }),
                pool_store._normalize_account({
                    "id": "acc_or",
                    "providerId": "openrouter",
                    "apiKey": "sk-or-v1-" + "fake1234567890abcdef1234567890",
                    "defaultModel": "nvidia/nemotron-3.5-super-vl:free",
                    "models": ["nvidia/nemotron-3.5-super-vl:free", "openrouter/free"],
                    "lastStatus": "healthy",
                    "inPool": True,
                }),
            ]
        }
        with mock.patch.object(pool_store, "load_pool_raw", return_value=fake_pool):
            c_prov = gateway_engine._select_candidates("provider:nvidia-nim")
            self.assertEqual(len(c_prov), 1)
            self.assertEqual(c_prov[0][0]["id"], "acc_nv")
            self.assertEqual(c_prov[0][1], "qwen/qwen4-35b-a3b")

            c_explicit = gateway_engine._select_candidates("openrouter::openrouter/free")
            self.assertEqual(len(c_explicit), 1)
            self.assertEqual(c_explicit[0][0]["id"], "acc_or")
            self.assertEqual(c_explicit[0][1], "openrouter/free")

            c_acc = gateway_engine._select_candidates("account:acc_nv")
            self.assertEqual(len(c_acc), 1)
            self.assertEqual(c_acc[0][0]["id"], "acc_nv")

    def test_custom_dropins_and_nvidia_preset_modernized(self) -> None:
        pool_store.reload_custom_provider_presets()
        for pid in ("kilo-code", "ovhcloud-ai-endpoints", "blockrun", "pollinations", "amd-token-factory", "iflytek-spark", "vaaya", "runcrate", "aihubmix"):
            self.assertIn(pid, pool_store.PRESET_BY_ID)
        self.assertIn("nemotron", pool_store.PRESET_BY_ID["nvidia-nim"]["defaultModel"])
        self.assertIn("qwen/qwen4-35b-a3b", pool_store.PRESET_BY_ID["nvidia-nim"]["freeModels"])

    def test_streaming_emits_route_headers_openai_and_anthropic(self) -> None:
        sse_lines = [
            b'data: {"id":"cmpl-1","model":"qwen/qwen4-35b-a3b","choices":[{"index":0,"delta":{"content":"Hi"}}]}\n',
            b'\n',
            b'data: {"id":"cmpl-1","model":"qwen/qwen4-35b-a3b","choices":[{"index":0,"delta":{"content":"!"},"finish_reason":"stop"}],"usage":{"prompt_tokens":5,"completion_tokens":2,"total_tokens":7}}\n',
            b'\n',
            b'data: [DONE]\n',
            b'\n',
        ]

        class _FakeResp:
            status = 200
            headers = {"Content-Type": "text/event-stream; charset=utf-8"}

            def __init__(self) -> None:
                self._i = 0

            def readline(self) -> bytes:
                if self._i < len(sse_lines):
                    b = sse_lines[self._i]
                    self._i += 1
                    return b
                return b""

            def __enter__(self) -> "_FakeResp":
                return self

            def __exit__(self, *args: object) -> bool:
                return False

        class _FakeOpener:
            def open(self, req: object, timeout: int = 30) -> _FakeResp:
                return _FakeResp()

        fake_acc = pool_store._normalize_account({
            "id": "acc_stream_test",
            "providerId": "nvidia-nim",
            "alias": "NVIDIA Test",
            "apiKey": "nvapi-" + "fake1234567890abcdef1234567890abcdef",
            "defaultModel": "qwen/qwen4-35b-a3b",
            "lastStatus": "healthy",
            "inPool": True,
        })

        seen_hdrs: list[dict[str, str]] = []
        chunks: list[bytes] = []

        def _hdr(st: int, ctype: str, extra: dict[str, str] | None = None) -> None:
            seen_hdrs.append({"status": str(st), "ctype": ctype, **(extra or {})})

        with (
            mock.patch.object(gateway_engine, "_select_candidates", return_value=[(fake_acc, "qwen/qwen4-35b-a3b", False)]),
            mock.patch.object(gateway_engine, "_opener_for_url", return_value=_FakeOpener()),
            mock.patch.object(pool_store, "record_account_call_outcome"),
            mock.patch.object(pool_store, "append_request_log"),
        ):
            ok, st, info = gateway_engine.route_chat_completion_stream(
                {"model": "auto:free", "messages": [{"role": "user", "content": "hi"}], "stream": True},
                _hdr,
                chunks.append,
            )
            self.assertTrue(ok)
            self.assertEqual(st, 200)
            self.assertEqual(seen_hdrs[0]["X-TokenSpring-Provider"], "nvidia-nim")
            self.assertEqual(seen_hdrs[0]["X-TokenSpring-Model"], "qwen/qwen4-35b-a3b")
            self.assertEqual(seen_hdrs[0]["X-TokenSpring-Billing"], "free")
            self.assertIn(b"data: [DONE]", b"".join(chunks))

            # Also verify Anthropic SSE bridge propagates X-TokenSpring-* headers and emits message_stop
            a_hdrs: list[dict[str, str]] = []
            a_chunks: list[bytes] = []

            def _ahdr(st2: int, ctype2: str, extra2: dict[str, str] | None = None) -> None:
                a_hdrs.append({"status": str(st2), "ctype": ctype2, **(extra2 or {})})

            ok_a, st_a, _ = anthropic_adapter.route_anthropic_messages_stream(
                {"model": "claude-sonnet-4", "max_tokens": 64, "stream": True, "messages": [{"role": "user", "content": "hi"}]},
                _ahdr,
                a_chunks.append,
            )
            self.assertTrue(ok_a)
            self.assertEqual(st_a, 200)
            self.assertEqual(a_hdrs[0]["X-TokenSpring-Provider"], "nvidia-nim")
            joined_a = b"".join(a_chunks).decode("utf-8")
            self.assertIn("event: message_start", joined_a)
            self.assertIn("event: content_block_delta", joined_a)
            self.assertIn("event: message_stop", joined_a)

    def test_app_html_script_syntax_and_guide_hooks(self) -> None:
        import re
        import shutil
        import subprocess

        html = (ROOT / "app.html").read_text(encoding="utf-8")
        self.assertIn('id="view-guide"', html)
        self.assertIn('id="pgRouteSel"', html)
        m = re.search(r"<script>([\s\S]*?)</script>", html)
        self.assertIsNotNone(m)
        if shutil.which("node"):
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
                tf.write(m.group(1))
                js_path = Path(tf.name)
            try:
                proc = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True, timeout=10)
                self.assertEqual(proc.returncode, 0, f"app.html JS syntax error:\n{proc.stderr}")
            finally:
                js_path.unlink(missing_ok=True)

    def test_per_model_402_auto_heal_and_multi_model_rotation(self) -> None:
        orig_data, orig_pool, orig_settings = pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH
        try:
            with tempfile.TemporaryDirectory() as td:
                pool_store.DATA_DIR = Path(td)
                pool_store.POOL_PATH = Path(td) / "pool.json"
                pool_store.SETTINGS_PATH = Path(td) / "settings.json"
                pool_store._atomic_write(pool_store.POOL_PATH, {"schemaVersion": 1, "accounts": []})
                acc = pool_store.upsert_account({
                    "providerId": "tencent-tokenhub",
                    "apiKey": "sk-fake-th-12345678901234567890",
                    "defaultModel": "deepseek/deepseek-flash",
                    "models": ["deepseek/deepseek-flash", "deepseek-v4.1-flash-1214", "step-5"],
                    "inPool": False,
                })["account"]

                def _fake_chat(a, model, msgs, **kw):
                    if model == "deepseek/deepseek-flash":
                        return False, 402, {}, "HTTP 402: free trial quota exhausted", 80
                    return True, 200, {"choices": [{"message": {"content": "OK"}}], "usage": {"total_tokens": 5}}, "", 120

                with (
                    mock.patch.object(gateway_engine, "_call_upstream_chat", side_effect=_fake_chat),
                    mock.patch.object(balance_checker, "_http_get_json", return_value=(200, {"data": []}, {}, "")),
                ):
                    healed_probe, healed_model = balance_checker._auto_heal_account_model(
                        acc["id"],
                        failed_model="deepseek/deepseek-flash",
                        failed_status=402,
                    )
                self.assertIsNotNone(healed_probe)
                self.assertEqual(healed_model, "deepseek-v4.1-flash-1214")
                updated = pool_store.get_account_secret(acc["id"])
                self.assertTrue(updated["inPool"])
                self.assertEqual(updated["defaultModel"], "deepseek-v4.1-flash-1214")
                self.assertIn("deepseek/deepseek-flash", updated["exhaustedModels"])

                # Multi-model rotation across live sibling models (must never pick exhausted deepseek/deepseek-flash)
                picked = {gateway_engine._select_candidates("auto:free")[0][1] for _ in range(4)}
                self.assertGreaterEqual(len(picked), 2)
                self.assertIn("deepseek-v4.1-flash-1214", picked)
                self.assertNotIn("deepseek/deepseek-flash", picked)
        finally:
            pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH = orig_data, orig_pool, orig_settings

    def test_daily_quota_first_and_context_aware_routing(self) -> None:
        fake_pool = {
            "accounts": [
                pool_store._normalize_account({
                    "id": "acc_ark",
                    "providerId": "volcengine-ark",
                    "apiKey": "ark-12345678901234567890",
                    "lastStatus": "healthy",
                    "ewmaLatencyMs": 700,
                    "priority": 95,
                    "inPool": True,
                }),
                pool_store._normalize_account({
                    "id": "acc_ms",
                    "providerId": "modelscope",
                    "apiKey": "ms-12345678901234567890",
                    "lastStatus": "healthy",
                    "ewmaLatencyMs": 1200,
                    "priority": 80,
                    "inPool": True,
                }),
                pool_store._normalize_account({
                    "id": "acc_groq",
                    "providerId": "groq",
                    "apiKey": "gsk_" + "12345678901234567890",
                    "lastStatus": "healthy",
                    "ewmaLatencyMs": 500,
                    "priority": 85,
                    "inPool": True,
                }),
                pool_store._normalize_account({
                    "id": "acc_sf",
                    "providerId": "siliconflow",
                    "apiKey": "pk-12345678901234567890",
                    "lastStatus": "healthy",
                    "ewmaLatencyMs": 400,
                    "priority": 90,
                    "inPool": True,
                }),
            ]
        }
        with (
            mock.patch.object(pool_store, "load_pool_raw", return_value=fake_pool),
            mock.patch.object(pool_store, "load_settings", return_value={"minModelQualityTier": "B", "blockedModelPatterns": []}),
        ):
            # Normal small prompt with daily_quota_first -> daily-reset (modelscope/groq) BEFORE expiring grant (ark) & permanent (sf)
            c_small = gateway_engine._select_candidates("auto:free", strategy="daily_quota_first", estimated_tokens=200)
            pids_small = [c[0]["providerId"] for c in c_small]
            self.assertEqual(set(pids_small[:2]), {"modelscope", "groq"})
            self.assertEqual(pids_small[2], "volcengine-ark")
            self.assertEqual(pids_small[3], "siliconflow")

            # Large 18k-token prompt -> skips groq (5k limit) & siliconflow (12k limit), prefers modelscope (64k) & ark (120k)!
            c_big = gateway_engine._select_candidates("auto:free", strategy="daily_quota_first", estimated_tokens=18000)
            pids_big = [c[0]["providerId"] for c in c_big]
            self.assertEqual(pids_big[0], "modelscope")
            self.assertEqual(pids_big[1], "volcengine-ark")
            self.assertIn("groq", pids_big[2:])

    def test_explicit_provider_model_rescues_402_with_sibling_model(self) -> None:
        orig_data, orig_pool, orig_settings, orig_logs = (
            pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH, pool_store.LOGS_PATH
        )
        try:
            with tempfile.TemporaryDirectory() as td:
                pool_store.DATA_DIR = Path(td)
                pool_store.POOL_PATH = Path(td) / "pool.json"
                pool_store.SETTINGS_PATH = Path(td) / "settings.json"
                pool_store.LOGS_PATH = Path(td) / "logs.jsonl"
                pool_store._atomic_write(pool_store.POOL_PATH, {"schemaVersion": 1, "accounts": []})
                pool_store.upsert_account({
                    "providerId": "tencent-tokenhub",
                    "apiKey": "sk-fake-th-12345678901234567890",
                    "defaultModel": "deepseek/deepseek-flash",
                    "models": ["deepseek/deepseek-flash", "deepseek-v4.1-flash-1214"],
                    "inPool": True,
                })

                def _fake_meta(a, model, msgs, **kw):
                    if model == "deepseek/deepseek-flash":
                        return False, 402, {}, "HTTP 402: exhausted", 60, {}
                    return True, 200, {"choices": [{"message": {"content": "SIBLING_OK"}}], "usage": {"total_tokens": 10}}, "", 90, {}

                with mock.patch.object(gateway_engine, "_call_upstream_chat_with_meta", side_effect=_fake_meta):
                    st, resp = gateway_engine.route_chat_completion({
                        "model": "tencent-tokenhub::deepseek/deepseek-flash",
                        "messages": [{"role": "user", "content": "hi"}],
                    })
                self.assertEqual(st, 200)
                self.assertEqual(resp["choices"][0]["message"]["content"], "SIBLING_OK")
                self.assertEqual(resp["x_tokenspring"]["actualModel"], "deepseek-v4.1-flash-1214")
        finally:
            pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH, pool_store.LOGS_PATH = (
                orig_data, orig_pool, orig_settings, orig_logs
            )

    def test_daily_review_generation_sanitized_and_saved_listing(self) -> None:
        orig_data, orig_pool, orig_settings, orig_logs = (
            pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH, pool_store.LOGS_PATH
        )
        try:
            with tempfile.TemporaryDirectory() as td:
                pool_store.DATA_DIR = Path(td)
                pool_store.POOL_PATH = Path(td) / "pool.json"
                pool_store.SETTINGS_PATH = Path(td) / "settings.json"
                pool_store.LOGS_PATH = Path(td) / "request-logs.jsonl"
                pool_store._atomic_write(pool_store.POOL_PATH, {"schemaVersion": 1, "accounts": []})
                pool_store.upsert_account({
                    "providerId": "groq",
                    "apiKey": "gsk_" + "supersecretreviewkey1234567890abcdef",
                    "inPool": True,
                })
                pool_store.LOGS_PATH.write_text(
                    "\n".join([
                        json.dumps({
                            "ts": "2026-12-22T10:15:00+08:00",
                            "ok": True,
                            "providerId": "groq",
                            "actualModel": "llama-3.3-70b-versatile",
                            "requestedModel": "auto:free",
                            "totalTokens": 1234,
                            "failoverCount": 1,
                            "source": "gateway",
                        }),
                        json.dumps({
                            "ts": "2026-12-22T10:16:00+08:00",
                            "ok": False,
                            "providerId": "groq",
                            "requestedModel": "auto:free",
                            "error": "HTTP 429: rate limit",
                            "source": "gateway",
                        }),
                    ]) + "\n",
                    encoding="utf-8",
                )

                res = daily_review.generate_daily_review("2026-12-22", save=True, in_process=True)
                self.assertTrue(res["ok"])
                self.assertEqual(res["date"], "2026-12-22")
                self.assertEqual(res["summary"]["requestsToday"], 2)
                self.assertEqual(res["summary"]["successCount"], 1)
                self.assertEqual(res["summary"]["failureCount"], 1)
                self.assertEqual(res["summary"]["failoverSaved"], 1)
                self.assertEqual(res["summary"]["totalTokens"], 1234)
                self.assertNotIn("supersecretreviewkey", json.dumps(res, ensure_ascii=False))
                self.assertTrue(Path(res["savedPath"]).is_file())

                saved = daily_review.list_saved_reviews(limit=10)
                self.assertEqual([x["date"] for x in saved], ["2026-12-22"])

                with self.assertRaises(ValueError):
                    daily_review.generate_daily_review("../etc/passwd", save=False, in_process=True)
        finally:
            pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH, pool_store.LOGS_PATH = (
                orig_data, orig_pool, orig_settings, orig_logs
            )

    def test_shared_sdks_sync_syntax_and_json_parser(self) -> None:
        import py_compile
        import shutil
        import subprocess

        sdk_py = ROOT / "sdk" / "tokenspring.py"
        sdk_mjs = ROOT / "sdk" / "tokenspring.mjs"
        shared_dir = ROOT.parent / "_shared"
        self.assertTrue(sdk_py.is_file() and sdk_mjs.is_file())
        if shared_dir.is_dir():
            self.assertEqual(sdk_py.read_text(encoding="utf-8"), (shared_dir / "tokenspring.py").read_text(encoding="utf-8"))
            self.assertEqual(sdk_mjs.read_text(encoding="utf-8"), (shared_dir / "tokenspring.mjs").read_text(encoding="utf-8"))

        for py_file in (sdk_py, ROOT / "daily_review.py", ROOT / "scripts" / "daily_review.py", ROOT / "scripts" / "tokenspring_cli.py"):
            py_compile.compile(str(py_file), doraise=True)

        if shutil.which("node"):
            proc = subprocess.run(["node", "--check", str(sdk_mjs)], capture_output=True, text=True, timeout=10)
            self.assertEqual(proc.returncode, 0, f"tokenspring.mjs syntax error:\n{proc.stderr}")

        if str(ROOT / "sdk") not in sys.path:
            sys.path.insert(0, str(ROOT / "sdk"))
        import tokenspring as ts_sdk

        self.assertEqual(ts_sdk.extract_json('{"ok":true,"n":3}'), {"ok": True, "n": 3})
        self.assertEqual(ts_sdk.extract_json('```json\n{"a":[1,2]}\n```'), {"a": [1, 2]})
        self.assertEqual(ts_sdk.extract_json('Here is the result:\n{"x":"y"}\nThanks!'), {"x": "y"})
        self.assertEqual(ts_sdk.extract_json('Output: [1, 2, 3] done'), [1, 2, 3])
        self.assertFalse(ts_sdk.TokenSpringClient(base_url="http://127.0.0.1:1").is_available(timeout=0.3))

    def test_agent_manifest_and_llms_txt_expose_review_and_sdks(self) -> None:
        manifest = balance_checker.build_agent_manifest()
        self.assertEqual(manifest["dailyReviewEndpoint"], "http://127.0.0.1:8789/api/review/daily")
        self.assertEqual(manifest["reviewsEndpoint"], "http://127.0.0.1:8789/api/reviews")
        self.assertEqual(manifest["cliCommand"], "tokenspring")
        self.assertIn("node", manifest["sharedSdks"])
        self.assertIn("python", manifest["sharedSdks"])
        llms = balance_checker.render_llms_txt()
        self.assertIn("/api/review/daily", llms)
        self.assertIn("/api/scheduler/status", llms)
        self.assertIn("sdk/tokenspring.mjs", llms)
        self.assertIn("tokenspring status", llms)

    def test_scheduler_priority_queue_backpressure_and_rpm_spreading(self) -> None:
        import threading

        sc = scheduler.GatewayScheduler(
            max_global_in_flight=2,
            max_batch_in_flight=1,
            max_queue_depth=2,
            max_concurrent_batch_jobs=1,
            wait_timeout_high=2.0,
            wait_timeout_normal=2.0,
            wait_timeout_low=2.0,
            rpm_safety_ratio=0.9,
        )

        # 1) Priority admission: fill global slots, queue low then high -> high must wake up BEFORE low
        h1 = sc.acquire_request_slot("normal")
        h2 = sc.acquire_request_slot("normal")
        self.assertTrue(h1.acquired and h2.acquired)

        order: list[str] = []
        ev_queued = threading.Barrier(3)

        def _waiter(label: str, prio: str) -> None:
            def _bg():
                pass
            ev_queued.wait()
            if label == "high":
                time.sleep(0.03)
            lease = sc.acquire_request_slot(prio, wait_timeout=2.0)
            if lease.acquired:
                order.append(label)
                time.sleep(0.02)
                lease.release()

        t_low = threading.Thread(target=_waiter, args=("low", "low"))
        t_high = threading.Thread(target=_waiter, args=("high", "high"))
        t_low.start()
        t_high.start()
        ev_queued.wait()
        time.sleep(0.12)  # both waiters now in queue; max_queue_depth=2 is FULL

        # Backpressure guard: 3rd waiter immediately rejected with 429
        rejected = sc.acquire_request_slot("normal", wait_timeout=0.5)
        self.assertFalse(rejected.acquired)
        self.assertGreater(rejected.retry_after_sec, 0)

        h1.release()
        h2.release()
        t_low.join(timeout=3)
        t_high.join(timeout=3)
        self.assertEqual(order, ["high", "low"])

        # 2) Per-channel concurrency & local RPM pre-throttling
        acc_tight = {"id": "acc_tight", "providerId": "gemini", "maxConcurrency": 1, "rpmLimit": 2}
        ok1, _ = sc.try_acquire_channel(acc_tight)
        ok2, reason2 = sc.try_acquire_channel(acc_tight)
        self.assertTrue(ok1)
        self.assertFalse(ok2)
        self.assertEqual(reason2, "channel_concurrency_cap")
        sc.release_channel("acc_tight")
        # rpmLimit=2 * 0.9 = 1 soft limit -> second request within 60s hits local RPM cap!
        ok3, reason3 = sc.try_acquire_channel(acc_tight)
        self.assertFalse(ok3)
        self.assertEqual(reason3, "channel_rpm_cap")

        # 3) Global bounded batch job queue & queued cancellation
        started: list[str] = []
        s1, q1 = sc.enqueue_batch_job("b1", lambda: started.append("b1"))
        s2, q2 = sc.enqueue_batch_job("b2", lambda: started.append("b2"))
        s3, q3 = sc.enqueue_batch_job("b3", lambda: started.append("b3"))
        self.assertEqual((s1, q1), (True, 0))
        self.assertEqual((s2, q2), (False, 1))
        self.assertEqual((s3, q3), (False, 2))
        self.assertTrue(sc.cancel_queued_batch_job("b2"))
        sc.finish_batch_job("b1")
        self.assertEqual(started, ["b1", "b3"])
        sc.finish_batch_job("b3")

    def test_in_flight_load_aware_candidate_spreading(self) -> None:
        scheduler.SCHEDULER.reset_for_tests()
        fake_pool = {
            "accounts": [
                pool_store._normalize_account({
                    "id": "acc_busy",
                    "providerId": "groq",
                    "apiKey": "gsk_" + "busy12345678901234567890",
                    "lastStatus": "healthy",
                    "ewmaLatencyMs": 300,
                    "priority": 95,
                    "inPool": True,
                }),
                pool_store._normalize_account({
                    "id": "acc_idle",
                    "providerId": "modelscope",
                    "apiKey": "ms-idle12345678901234567890",
                    "lastStatus": "healthy",
                    "ewmaLatencyMs": 800,
                    "priority": 80,
                    "inPool": True,
                }),
            ]
        }
        try:
            ok, _ = scheduler.SCHEDULER.try_acquire_channel(fake_pool["accounts"][0])
            self.assertTrue(ok)
            with mock.patch.object(pool_store, "load_pool_raw", return_value=fake_pool):
                cands = gateway_engine._select_candidates("auto:free", strategy="daily_quota_first")
                self.assertEqual(cands[0][0]["id"], "acc_idle")
        finally:
            scheduler.SCHEDULER.reset_for_tests()

    def test_auto_daily_free_strictly_daily_reset_only_and_low_priority(self) -> None:
        fake_pool = {
            "accounts": [
                pool_store._normalize_account({
                    "id": "acc_daily",
                    "providerId": "groq",
                    "apiKey": "gsk_" + "daily1234567890123456789",
                    "lastStatus": "healthy",
                    "inPool": True,
                }),
                pool_store._normalize_account({
                    "id": "acc_exp",
                    "providerId": "tencent-tokenhub",
                    "apiKey": "th_" + "exp12345678901234567890",
                    "lastStatus": "healthy",
                    "inPool": True,
                }),
                pool_store._normalize_account({
                    "id": "acc_perm",
                    "providerId": "zhipu",
                    "apiKey": "zp_" + "perm1234567890123456789",
                    "lastStatus": "healthy",
                    "inPool": True,
                }),
                pool_store._normalize_account({
                    "id": "acc_paid",
                    "providerId": "deepseek",
                    "apiKey": "sk-" + "paid1234567890123456789",
                    "lastStatus": "healthy",
                    "inPool": True,
                }),
            ]
        }
        with mock.patch.object(pool_store, "load_pool_raw", return_value=fake_pool):
            cands = gateway_engine._select_candidates("auto:daily-free", strategy="daily_quota_first")
            cand_ids = [c[0]["id"] for c in cands]
            self.assertEqual(cand_ids, ["acc_daily"])
        self.assertEqual(
            scheduler.infer_request_priority(requested_model="auto:daily-free"),
            (scheduler.PRIORITY_LOW, "low"),
        )

    def test_pollinations_402_free_limit_and_runcrate_key_detection(self) -> None:
        self.assertEqual(balance_checker.detect_provider_from_key("rc_live_" + "abcdef1234567890abcdef1234"), "runcrate")
        diag = balance_checker.classify_probe_error(
            402,
            'HTTP 402: {"status":402,"error":{"code":"FREE_LIMIT","message":"Free limit reached: 1 reply every 45 seconds"}}',
            "pollinations",
        )
        self.assertEqual(diag["category"], "rate_limited")
        self.assertFalse(diag["isHardFailure"])
        for cn_host in ("developer.amd.com.cn", "xf-yun.com", "sensenova.cn", "qnaigc.com", "moark.com"):
            self.assertIn(cn_host, gateway_engine.DIRECT_CN_HOSTS)

    def test_discovery_engine_connected_sync_and_keyless_auto_enroll(self) -> None:
        orig_data = pool_store.DATA_DIR
        orig_pool = pool_store.POOL_PATH
        orig_settings = pool_store.SETTINGS_PATH
        orig_custom = pool_store.CUSTOM_PROVIDERS_DIR
        try:
            with tempfile.TemporaryDirectory() as td:
                td_p = Path(td)
                pool_store.DATA_DIR = td_p / "data"
                pool_store.POOL_PATH = pool_store.DATA_DIR / "pool.json"
                pool_store.SETTINGS_PATH = pool_store.DATA_DIR / "settings.json"
                pool_store.CUSTOM_PROVIDERS_DIR = td_p / "custom.d"
                pool_store.DATA_DIR.mkdir(parents=True, exist_ok=True)
                pool_store.CUSTOM_PROVIDERS_DIR.mkdir(parents=True, exist_ok=True)
                pool_store._atomic_write(pool_store.POOL_PATH, {"schemaVersion": 1, "accounts": []})
                pool_store.upsert_account({
                    "providerId": "groq",
                    "apiKey": "gsk_" + "disc1234567890abcdef12345678",
                    "defaultModel": "llama-3.3-70b-versatile",
                    "models": ["llama-3.3-70b-versatile"],
                    "inPool": True,
                })
                # Paid-only deepseek must NEVER be auto-synced with discovered models
                pool_store.upsert_account({
                    "providerId": "deepseek",
                    "apiKey": "sk-" + "paid1234567890abcdef12345678",
                    "defaultModel": "deepseek-chat",
                    "models": ["deepseek-chat"],
                    "inPool": True,
                })

                fake_catalogs = {
                    "mvalentsev_catalog": {
                        "ok": True,
                        "count": 3,
                        "providers": {
                            "groq": {
                                "providerId": "groq",
                                "name": "Groq",
                                "baseUrl": "https://api.groq.com/openai/v1",
                                "isKeyless": False,
                                "cnDirect": False,
                                "envKeys": ["GROQ_API_KEY"],
                                "models": ["qwen/qwen3.8-27b", "openai/gpt-oss-120b"],
                                "sources": ["mvalentsev"],
                            },
                            "demo-keyless-cloud": {
                                "providerId": "demo-keyless-cloud",
                                "name": "Demo Keyless Cloud",
                                "baseUrl": "https://keyless.demo.example/v1",
                                "isKeyless": True,
                                "cnDirect": False,
                                "envKeys": [],
                                "models": ["deepseek-v4.1-flash-free"],
                                "sources": ["mvalentsev"],
                            },
                            "demo-cn-free": {
                                "providerId": "demo-cn-free",
                                "name": "Demo CN Free",
                                "baseUrl": "https://api.demo.cn/v1",
                                "isKeyless": False,
                                "cnDirect": True,
                                "envKeys": ["DEMO_CN_KEY"],
                                "models": ["glm-5.3-flash"],
                                "sources": ["mvalentsev"],
                            },
                        },
                    },
                    "openrouter_free": {"ok": True, "count": 1, "models": [{"id": "google/gemma-4-31b-it:free", "name": "Gemma 4", "contextLength": 262144, "supportsTools": True, "ageDays": 2.0, "isNew7d": True}]},
                    "clawlabs_ranked": {"ok": True, "count": 0, "models": []},
                    "freellm_status": {"ok": True, "count": 0, "providers": {}},
                    "radar_overview": {"ok": True, "providers": []},
                    "sourceStats": [{"id": "mvalentsev_catalog", "ok": True, "count": 3, "error": ""}],
                }
                with (
                    mock.patch.object(discovery_engine, "_fetch_all_catalogs", return_value=fake_catalogs),
                    mock.patch.object(discovery_engine, "_scan_live_free_models_for_account", return_value=[]),
                    mock.patch.object(discovery_engine, "_probe_single_model", return_value=(True, 200, 420, "OK")),
                ):
                    rep = discovery_engine.run_discovery_cycle(
                        sync_connected=True,
                        probe_new_models=True,
                        auto_enroll_keyless=True,
                        save_digest=True,
                    )
                self.assertTrue(rep["ok"])
                self.assertEqual(rep["summary"]["connectedModelAdditionsCount"], 2)
                self.assertEqual(rep["summary"]["keylessAutoEnrolledCount"], 1)
                self.assertEqual(rep["keylessAutoEnrolled"][0]["providerId"], "demo-keyless-cloud")
                self.assertTrue(Path(rep["keylessAutoEnrolled"][0]["filePath"]).is_file())
                self.assertTrue(Path(rep["digestPath"]).is_file())
                # Verify groq received the new verified models and demo-keyless-cloud was auto-enrolled
                accs_by_pid = {a["providerId"]: a for a in pool_store.load_pool_raw()["accounts"]}
                self.assertIn("qwen/qwen3.8-27b", accs_by_pid["groq"]["models"])
                self.assertIn("demo-keyless-cloud", accs_by_pid)
                self.assertEqual(accs_by_pid["demo-keyless-cloud"]["apiKey"], "no-key")
                # Clean up mutated PRESET_BY_ID
                pool_store.PROVIDER_PRESETS[:] = [x for x in pool_store.PROVIDER_PRESETS if x["providerId"] != "demo-keyless-cloud"]
                pool_store.PRESET_BY_ID.pop("demo-keyless-cloud", None)
        finally:
            pool_store.DATA_DIR = orig_data
            pool_store.POOL_PATH = orig_pool
            pool_store.SETTINGS_PATH = orig_settings
            pool_store.CUSTOM_PROVIDERS_DIR = orig_custom

    def test_model_quality_tiers_filtering_blacklist_and_probe_evaluator(self) -> None:
        # Strict S / A / B / BLOCK classification checks
        # S: true non-Flash flagships & >=100B+ models only
        self.assertEqual(model_quality.classify_model("deepseek-v4-pro-0813")["tier"], "S")
        self.assertEqual(model_quality.classify_model("glm-5.4")["tier"], "S")
        self.assertEqual(model_quality.classify_model("kimi-k3.1-pro")["tier"], "S")
        self.assertEqual(model_quality.classify_model("gpt-oss-120b")["tier"], "S")
        self.assertEqual(model_quality.classify_model("reflection/beam-contributor")["tier"], "S")
        # A: next-gen Flash/Turbo & 24B-70B strong workhorses (must NOT inflate S)
        self.assertEqual(model_quality.classify_model("deepseek-v4.1-flash-1214")["tier"], "A")
        self.assertEqual(model_quality.classify_model("glm-5.3-flash")["tier"], "A")
        self.assertEqual(model_quality.classify_model("qwen/qwen3.8-27b")["tier"], "A")
        self.assertEqual(model_quality.classify_model("Qwen/Qwen4-35B-A3B")["tier"], "A")
        self.assertEqual(model_quality.classify_model("gemma-4-31b-it")["tier"], "A")
        self.assertEqual(model_quality.classify_model("gemini-3.5-flash-lite")["tier"], "A")
        self.assertEqual(model_quality.classify_model("nvidia/nemotron-3.5-lightning:free")["tier"], "A")
        # B: 7B-20B lightweight, older-gen Flash/Lite, and opaque auto-routers
        self.assertEqual(model_quality.classify_model("THUDM/GLM-4-9B-0414")["tier"], "B")
        self.assertEqual(model_quality.classify_model("Qwen/Qwen2.5-7B-Instruct")["tier"], "B")
        self.assertEqual(model_quality.classify_model("glm-4.5-flash")["tier"], "B")
        self.assertEqual(model_quality.classify_model("gpt-oss-20b")["tier"], "B")
        self.assertEqual(model_quality.classify_model("openrouter/free")["tier"], "B")
        self.assertEqual(model_quality.classify_model("openai-fast")["tier"], "B")
        # BLOCK: translation-only, guards, <=4B toys, deprecated ~ aliases, sick, custom patterns
        self.assertTrue(model_quality.classify_model("tencent/Hunyuan-MT-7B")["blocked"])
        self.assertTrue(model_quality.classify_model("hy-mt2-lite")["blocked"])
        self.assertTrue(model_quality.classify_model("nvidia/nemotron-3.5-bolt")["blocked"])
        self.assertTrue(model_quality.classify_model("particle-ai/particle-1:free")["blocked"])
        self.assertTrue(model_quality.classify_model("qwen/qwen3.5-0.8b")["blocked"])
        self.assertTrue(model_quality.classify_model("~z-ai/glm-latest:free")["blocked"])
        self.assertTrue(model_quality.classify_model("any-model", claw_health="sick")["blocked"])
        self.assertTrue(model_quality.classify_model("custom/weak-test", blocked_patterns=["*weak*"])["blocked"])

        # Quality probe JSON + arithmetic evaluator
        ok1, sc1, _ = model_quality.evaluate_quality_probe_reply('{"ok":true,"ans":17}')
        self.assertTrue(ok1 and sc1 >= 90)
        ok2, _, _ = model_quality.evaluate_quality_probe_reply('{"ok":true,"ans":16}')
        self.assertFalse(ok2)
        ok3, _, _ = model_quality.evaluate_quality_probe_reply("Hello! Seems like we've been in a bit of a mood.")
        self.assertFalse(ok3)

        # Gateway auto:free under minModelQualityTier="A" excludes B-tier siliconflow & blocked models when S/A exist
        fake_pool = {
            "accounts": [
                pool_store._normalize_account({
                    "id": "acc_s",
                    "providerId": "groq",
                    "apiKey": "gsk_" + "qual12345678901234567890",
                    "defaultModel": "gpt-oss-120b",
                    "models": ["gpt-oss-120b"],
                    "lastStatus": "healthy",
                    "inPool": True,
                }),
                pool_store._normalize_account({
                    "id": "acc_a",
                    "providerId": "gemini",
                    "apiKey": "AIza" + "qual12345678901234567890123456789",
                    "defaultModel": "gemini-3.5-flash-lite",
                    "models": ["gemini-3.5-flash-lite"],
                    "lastStatus": "healthy",
                    "inPool": True,
                }),
                pool_store._normalize_account({
                    "id": "acc_b",
                    "providerId": "siliconflow",
                    "apiKey": "pk-" + "qual1234567890123456789012345678",
                    "defaultModel": "THUDM/GLM-4-9B-0414",
                    "models": ["THUDM/GLM-4-9B-0414", "tencent/Hunyuan-MT-7B"],
                    "lastStatus": "healthy",
                    "inPool": True,
                }),
            ]
        }
        with (
            mock.patch.object(pool_store, "load_pool_raw", return_value=fake_pool),
            mock.patch.object(pool_store, "load_settings", return_value={"minModelQualityTier": "A", "blockedModelPatterns": model_quality.DEFAULT_BLOCKED_MODEL_PATTERNS}),
        ):
            cands_a = gateway_engine._select_candidates("auto:free", strategy="priority_round_robin")
            self.assertEqual({c[0]["id"] for c in cands_a}, {"acc_s", "acc_a"})
            self.assertEqual(cands_a[0][0]["id"], "acc_s")  # S-tier ranks ahead of A-tier

        with (
            mock.patch.object(pool_store, "load_pool_raw", return_value=fake_pool),
            mock.patch.object(pool_store, "load_settings", return_value={"minModelQualityTier": "S", "blockedModelPatterns": []}),
        ):
            cands_s = gateway_engine._select_candidates("auto:strong", strategy="priority_round_robin")
            self.assertEqual([c[0]["id"] for c in cands_s], ["acc_s"])

    def test_retired_paid_only_providers_filtered_across_all_surfaces(self) -> None:
        # 1. pool_store recognizes retired/paid-only providers (Mistral, Runcrate, AIHubMix, Cerebras, Infron, etc.)
        for pid in ("mistral", "runcrate", "aihubmix", "deepseek", "moonshot", "huggingface", "cerebras", "sambanova", "infron", "llm7-io", "aion-labs", "axforge", "ollama-cloud"):
            self.assertTrue(pool_store.is_retired_or_paid_provider(pid), f"{pid} must be flagged retired/paid")
            self.assertTrue(gateway_engine._is_paid_only_provider(pid), f"{pid} must be blocked from auto:free")
        for live_free in ("cloudflare-workers-ai", "amd-token-factory", "cohere", "inferaft", "longcat", "crowllm", "inferall", "bazaarlink", "orcarouter", "meganova", "opper", "supertoken", "tokenrouter"):
            self.assertFalse(pool_store.is_retired_or_paid_provider(live_free), f"{live_free} must remain free-eligible")

        # 2. CDP "claim free key" picker hides retiredFree providers
        cdp_pids = {p["providerId"] for p in cdp_claim_engine.list_cdp_providers()["providers"]}
        self.assertNotIn("mistral", cdp_pids)
        self.assertNotIn("runcrate", cdp_pids)
        self.assertNotIn("cerebras", cdp_pids)
        self.assertIn("cloudflare-workers-ai", cdp_pids)
        self.assertIn("amd-token-factory", cdp_pids)
        self.assertIn("orcarouter", cdp_pids)
        self.assertIn("inferall", cdp_pids)

        # 3. Discovery engine never surfaces mistral/runcrate as free opportunities and rejects activation
        fake_universe = {
            "mistral": {"providerId": "mistral", "name": "Mistral", "baseUrl": "https://api.mistral.ai/v1", "models": ["mistral-small-latest"], "quota": "Free", "sources": ["test"]},
            "runcrate": {"providerId": "runcrate", "name": "Runcrate", "baseUrl": "https://api.runcrate.ai/v1", "models": ["deepseek-ai/DeepSeek-V4.1-Flash"], "quota": "Free", "sources": ["test"]},
            "freshfree": {"providerId": "freshfree", "name": "FreshFree", "baseUrl": "https://api.freshfree.example/v1", "models": ["qwen3.8-27b"], "quota": "Daily free", "sources": ["test"]},
        }
        with mock.patch.object(pool_store, "load_pool_raw", return_value={"accounts": []}):
            opps, _ = discovery_engine.build_opportunities(fake_universe, {})
        opp_pids = {o["providerId"] for o in opps}
        self.assertNotIn("mistral", opp_pids)
        self.assertNotIn("runcrate", opp_pids)
        self.assertIn("freshfree", opp_pids)

        act_m = discovery_engine.activate_discovered_provider("mistral")
        self.assertFalse(act_m.get("ok"))
        act_r = discovery_engine.activate_discovered_provider("runcrate")
        self.assertFalse(act_r.get("ok"))

        # 4. Radar bridge filters retired/paid providers out of recommendations
        fake_mod = mock.MagicMock()
        fake_mod.get_overview.return_value = {
            "ok": True,
            "providers": [
                {"id": "mistral", "name": "Mistral", "baseUrl": "https://api.mistral.ai/v1"},
                {"id": "runcrate", "name": "Runcrate", "baseUrl": "https://api.runcrate.ai/v1"},
                {"id": "cohere", "name": "Cohere", "baseUrl": "https://api.cohere.com/compatibility/v1"},
            ],
        }
        with mock.patch.object(radar_bridge, "_load_radar_module", return_value=fake_mod):
            ov = radar_bridge.get_radar_overview()
        radar_pids = {p["id"] for p in ov.get("providers") or []}
        self.assertNotIn("mistral", radar_pids)
        self.assertNotIn("runcrate", radar_pids)
        self.assertIn("cohere", radar_pids)
        retired_ids = {p["id"] for p in ov.get("filteredRetiredProviders") or []}
        self.assertEqual(retired_ids, {"mistral", "runcrate"})

        # 5. Free model catalog showcase builder excludes retired/paid providers and emits valid markdown
        cat = pool_store.build_free_model_catalog(include_markdown=True)
        self.assertTrue(cat.get("ok"))
        cat_pids = {p["providerId"] for p in cat.get("platforms") or []}
        self.assertNotIn("mistral", cat_pids)
        self.assertNotIn("runcrate", cat_pids)
        self.assertIn("markdown", cat)
        self.assertIn("已过滤的付费 / 停用免费平台", cat["markdown"])

    def test_mcp_server_jsonrpc_and_manifest_exposure(self) -> None:
        # 1. MCP initialize & tools/list
        init_resp = mcp_server.handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, in_process=True)
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "tokenspring-mcp")
        self.assertEqual(init_resp["result"]["serverInfo"]["repository"], "https://github.com/diankourenxia/tokenspring")

        list_resp = mcp_server.handle_jsonrpc_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, in_process=True)
        tool_names = {t["name"] for t in list_resp["result"]["tools"]}
        for req_tool in ("tokenspring_status", "tokenspring_list_models", "tokenspring_chat", "tokenspring_quality_audit", "tokenspring_discover", "tokenspring_retired_providers"):
            self.assertIn(req_tool, tool_names)

        # 2. MCP tools/call: retired providers & status (in-process)
        ret_resp = mcp_server.handle_jsonrpc_message({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "tokenspring_retired_providers", "arguments": {}},
        }, in_process=True)
        self.assertFalse(ret_resp["result"]["isError"])
        ret_payload = json.loads(ret_resp["result"]["content"][0]["text"])
        ret_pids = {x["providerId"] for x in ret_payload["retiredProviders"]}
        self.assertTrue({"mistral", "runcrate", "aihubmix"}.issubset(ret_pids))

        # 3. Manifest & llms.txt expose MCP, GitHub repo, and public Runtime showcase URL
        manifest = balance_checker.build_agent_manifest()
        self.assertEqual(manifest.get("gitRepo"), "https://github.com/diankourenxia/tokenspring")
        self.assertEqual(manifest.get("publicShowcaseUrl"), "https://tokenspring.wodeapp.cn")
        self.assertEqual(manifest.get("mcpHttpEndpoint"), "http://127.0.0.1:8789/mcp")
        llms_txt = balance_checker.render_llms_txt()
        self.assertIn("https://github.com/diankourenxia/tokenspring", llms_txt)
        self.assertIn("https://tokenspring.wodeapp.cn", llms_txt)
        self.assertIn("POST http://127.0.0.1:8789/mcp", llms_txt)

    def test_cors_and_control_plane_origin_guard(self) -> None:
        import serve

        # Static trusted origin checks
        self.assertTrue(serve.TokenSpringHandler._is_trusted_browser_origin(""))
        self.assertTrue(serve.TokenSpringHandler._is_trusted_browser_origin("http://127.0.0.1:8789"))
        self.assertTrue(serve.TokenSpringHandler._is_trusted_browser_origin("http://localhost:5173"))
        self.assertTrue(serve.TokenSpringHandler._is_trusted_browser_origin("chrome-extension://abcdefghijklmnop"))
        self.assertTrue(serve.TokenSpringHandler._is_trusted_browser_origin("tauri://localhost"))
        self.assertFalse(serve.TokenSpringHandler._is_trusted_browser_origin("https://evil.example.com"))
        self.assertFalse(serve.TokenSpringHandler._is_trusted_browser_origin("http://127.0.0.1.evil.com"))

        # Live local server HTTP check: evil Origin must be rejected with 403 on control-plane /api/*
        import http.client
        import threading
        from http.server import ThreadingHTTPServer

        srv = ThreadingHTTPServer(("127.0.0.1", 0), serve.TokenSpringHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            # 1. Cross-origin GET to /api/settings -> 403
            c1 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c1.request("GET", "/api/settings", headers={"Origin": "https://evil.example.com"})
            r1 = c1.getresponse()
            r1.read()
            self.assertEqual(r1.status, 403)
            self.assertIsNone(r1.getheader("Access-Control-Allow-Origin"))
            c1.close()

            # 2. Cross-site POST to /api/billing/budget (CSRF) -> 403
            c2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c2.request(
                "POST",
                "/api/billing/budget",
                body=b'{"paidFallbackEnabled":true}',
                headers={"Content-Type": "application/json", "Sec-Fetch-Site": "cross-site"},
            )
            r2 = c2.getresponse()
            r2.read()
            self.assertEqual(r2.status, 403)
            c2.close()

            # 3. Same-origin / Chrome extension GET to /api/settings -> 200 with reflected Origin
            c3 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            ext_origin = "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
            c3.request("GET", "/api/settings", headers={"Origin": ext_origin})
            r3 = c3.getresponse()
            r3.read()
            self.assertEqual(r3.status, 200)
            self.assertEqual(r3.getheader("Access-Control-Allow-Origin"), ext_origin)
            c3.close()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_pool_atomic_write_0600_and_mtime_cache_isolation(self) -> None:
        import os
        import stat
        import tempfile

        orig_data, orig_pool, orig_settings = pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH
        try:
            with tempfile.TemporaryDirectory() as td:
                pool_store.DATA_DIR = Path(td)
                pool_store.POOL_PATH = Path(td) / "pool.json"
                pool_store.SETTINGS_PATH = Path(td) / "settings.json"
                pool_store.clear_caches()

                pool_store.save_pool_raw({"schemaVersion": 1, "accounts": []})
                if os.name == "posix":
                    mode = stat.S_IMODE(pool_store.POOL_PATH.stat().st_mode)
                    self.assertEqual(mode, 0o600)

                # Mutating returned dict must NOT poison cached copy
                d1 = pool_store.load_pool_raw()
                d1["accounts"].append({"id": "mutated_only_in_mem"})
                d2 = pool_store.load_pool_raw()
                self.assertEqual(len(d2["accounts"]), 0)
        finally:
            pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH = orig_data, orig_pool, orig_settings
            pool_store.clear_caches()

    def test_keep_alive_direct_opener_reuses_sockets_and_handles_http_errors(self) -> None:
        import ssl
        import threading
        import urllib.error
        import urllib.request
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class _H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                return

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or "0")
                if n:
                    self.rfile.read(n)
                if self.path == "/429":
                    b = b'{"error":{"message":"slow down"}}'
                    self.send_response(429)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(b)))
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    self.wfile.write(b)
                    return
                b = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                self.wfile.write(b)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        opener = gateway_engine._PooledDirectOpener(ssl.create_default_context())
        try:
            for _ in range(5):
                req = urllib.request.Request(f"http://127.0.0.1:{port}/ok", data=b"{}", method="POST")
                with opener.open(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.read(), b'{"ok":true}')
            st = opener.stats()
            self.assertEqual(st["freshConnects"], 1)
            self.assertGreaterEqual(st["keepAliveHits"], 4)

            req429 = urllib.request.Request(f"http://127.0.0.1:{port}/429", data=b"{}", method="POST")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(req429, timeout=5)
            self.assertEqual(ctx.exception.code, 429)
        finally:
            opener.close_all()
            srv.shutdown()
            srv.server_close()

    def test_savings_card_stats_and_svg_never_leak_keys(self) -> None:
        fake_pool = {
            "accounts": [
                {
                    "id": "acc_s1",
                    "providerId": "modelscope",
                    "providerName": "ModelScope",
                    "alias": "MS Free",
                    "baseUrl": "https://api-inference.modelscope.cn/v1",
                    "apiKey": "ms-ultra-secret-token-should-never-appear",
                    "defaultModel": "Qwen/Qwen4-35B-A3B",
                    "models": ["Qwen/Qwen4-35B-A3B"],
                    "enabled": True,
                    "inPool": True,
                    "dailyLimit": 2000,
                    "usedToday": 120,
                    "totalCalls": 1500,
                    "totalSuccess": 1485,
                    "totalTokens": 2_500_000,
                    "lastStatus": "healthy",
                }
            ]
        }
        with mock.patch.object(pool_store, "load_pool_raw", return_value=fake_pool):
            card = pool_store.compute_savings_card()
            self.assertTrue(card["ok"])
            self.assertEqual(card["totalCalls"], 1500)
            self.assertGreater(card["estimatedSavedUsd"], 5.0)
            self.assertIn("TokenSpring", card["shareTextEn"])
            svg = pool_store.render_savings_card_svg(card)
            self.assertTrue(svg.startswith("<svg"))
            self.assertIn("2.50M", svg)
            self.assertNotIn("ms-ultra-secret-token-should-never-appear", svg)
            self.assertNotIn("ms-ultra-secret-token-should-never-appear", json.dumps(card, ensure_ascii=False))

    def test_modelscope_per_model_429_isolation_and_2000_daily_limit(self) -> None:
        self.assertEqual(pool_store.PRESET_BY_ID["modelscope"]["dailyLimit"], 2000)
        orig_data, orig_pool, orig_settings = pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH
        try:
            with tempfile.TemporaryDirectory() as td:
                pool_store.DATA_DIR = Path(td)
                pool_store.POOL_PATH = Path(td) / "pool.json"
                pool_store.SETTINGS_PATH = Path(td) / "settings.json"
                pool_store.clear_caches()
                pool_store._atomic_write(pool_store.POOL_PATH, {"schemaVersion": 1, "accounts": []})
                saved = pool_store.upsert_account({
                    "providerId": "modelscope",
                    "alias": "魔搭测试号",
                    "apiKey": "ms-12345678-abcd-ef01-2345-6789abcdef01",
                    "defaultModel": "Qwen/Qwen3.8-Flash-Next",
                    "models": ["Qwen/Qwen3.8-Flash-Next", "Qwen/Qwen4-35B-A3B"],
                    "dailyLimit": 2000,
                    "enabled": True,
                    "inPool": True,
                    "modelRotation": False,
                })
                aid = saved["account"]["id"]
                calls: list[str] = []

                def fake_call(acc, model_id, messages, **kwargs):
                    calls.append(model_id)
                    if model_id == "Qwen/Qwen3.8-Flash-Next":
                        return False, 429, {}, "HTTP 429: Daily quota exceeded for this model", 120, {}
                    return True, 200, {
                        "id": "chatcmpl-ms-ok",
                        "choices": [{"message": {"role": "assistant", "content": "OK"}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
                    }, "", 80, {}

                with (
                    mock.patch.object(gateway_engine, "_call_upstream_chat_with_meta", side_effect=fake_call),
                    mock.patch.object(pool_store, "append_request_log"),
                ):
                    st1, _ = gateway_engine.route_chat_completion({
                        "model": f"account:{aid}",
                        "messages": [{"role": "user", "content": "hi"}],
                    })
                    # First attempt fails on model A (429 daily quota), isolates only model A and keeps account active
                    self.assertEqual(st1, 429)
                    acc_after = pool_store.get_account_secret(aid)
                    self.assertIn("Qwen/Qwen3.8-Flash-Next", acc_after.get("exhaustedModels") or {})
                    self.assertEqual(acc_after.get("defaultModel"), "Qwen/Qwen4-35B-A3B")
                    self.assertEqual(float(acc_after.get("cooldownUntil") or 0.0), 0.0)

                    # Immediate next call rotates cleanly to sibling model B and succeeds HTTP 200
                    st2, resp2 = gateway_engine.route_chat_completion({
                        "model": f"account:{aid}",
                        "messages": [{"role": "user", "content": "hi"}],
                    })
                    self.assertEqual(st2, 200)
                    self.assertEqual(resp2["x_tokenspring"]["actualModel"], "Qwen/Qwen4-35B-A3B")
                    self.assertEqual(calls, ["Qwen/Qwen3.8-Flash-Next", "Qwen/Qwen4-35B-A3B"])

                # When the last remaining sibling also hits 429, whole-account cooldown should engage
                with (
                    mock.patch.object(
                        gateway_engine,
                        "_call_upstream_chat_with_meta",
                        return_value=(False, 429, {}, "HTTP 429: Daily quota exceeded", 110, {}),
                    ),
                    mock.patch.object(pool_store, "append_request_log"),
                ):
                    st3, _ = gateway_engine.route_chat_completion({
                        "model": f"account:{aid}",
                        "messages": [{"role": "user", "content": "hi"}],
                    })
                    self.assertEqual(st3, 429)
                    acc_exhausted = pool_store.get_account_secret(aid)
                    self.assertIn("Qwen/Qwen4-35B-A3B", acc_exhausted.get("exhaustedModels") or {})
                    self.assertGreater(float(acc_exhausted.get("cooldownUntil") or 0.0), 0.0)

                # Account-wide "insufficient balance" 429 must bypass per-model isolation and cool whole account directly
                saved2 = pool_store.upsert_account({
                    "providerId": "modelscope",
                    "alias": "魔搭全号耗尽测试",
                    "apiKey": "ms-87654321-abcd-ef01-2345-6789abcdef01",
                    "defaultModel": "Qwen/Qwen3.8-Flash-Next",
                    "models": ["Qwen/Qwen3.8-Flash-Next", "Qwen/Qwen4-35B-A3B"],
                    "dailyLimit": 2000,
                    "enabled": True,
                    "inPool": True,
                    "modelRotation": False,
                })
                aid2 = saved2["account"]["id"]
                with (
                    mock.patch.object(
                        gateway_engine,
                        "_call_upstream_chat_with_meta",
                        return_value=(False, 429, {}, 'HTTP 429: {"error":{"message":"insufficient balance"}}', 95, {}),
                    ),
                    mock.patch.object(pool_store, "append_request_log"),
                ):
                    st4, _ = gateway_engine.route_chat_completion({
                        "model": f"account:{aid2}",
                        "messages": [{"role": "user", "content": "hi"}],
                    })
                    self.assertEqual(st4, 429)
                    acc2 = pool_store.get_account_secret(aid2)
                    self.assertEqual(acc2.get("exhaustedModels") or {}, {})
                    self.assertGreater(float(acc2.get("cooldownUntil") or 0.0), 0.0)
        finally:
            pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH = orig_data, orig_pool, orig_settings
            pool_store.clear_caches()

    def test_sniffer_dual_track_etag_auto_enroll_sse_and_community_ai(self) -> None:
        orig_data, orig_pool, orig_settings = pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH
        try:
            with tempfile.TemporaryDirectory() as td:
                pool_store.DATA_DIR = Path(td)
                pool_store.POOL_PATH = Path(td) / "pool.json"
                pool_store.SETTINGS_PATH = Path(td) / "settings.json"
                pool_store.clear_caches()
                pool_store._atomic_write(pool_store.POOL_PATH, {"schemaVersion": 1, "accounts": []})
                saved = pool_store.upsert_account({
                    "providerId": "openrouter",
                    "alias": "OR嗅探测试",
                    "apiKey": "sk-or-v1-test1234567890abcdef1234567890abcdef",
                    "defaultModel": "z-ai/glm-5.3:free",
                    "models": ["z-ai/glm-5.3:free"],
                    "enabled": True,
                    "inPool": True,
                })
                aid = saved["account"]["id"]

                # Subscribe SSE listener before runs
                snap0, q = sniffer_engine.subscribe()
                self.assertTrue(snap0["ok"])
                try:
                    # 1) Fast Track baseline seed + delta detection + HTTP 304
                    call_n = {"or": 0}

                    def fake_fetch(url, etag="", last_modified="", force=False, timeout=12):
                        if "openrouter.ai" in url:
                            call_n["or"] += 1
                            if call_n["or"] == 1:
                                body = json.dumps({"data": [{"id": "z-ai/glm-5.3:free", "context_length": 128000}]})
                                return {"ok": True, "status": 200, "notModified": False, "etag": '"or-v1"', "lastModified": "", "body": body, "latencyMs": 30, "error": ""}
                            body = json.dumps({"data": [
                                {"id": "z-ai/glm-5.3:free", "context_length": 128000},
                                {"id": "deepseek/deepseek-v4.1-flash:free", "context_length": 128000},
                            ]})
                            return {"ok": True, "status": 200, "notModified": False, "etag": '"or-v2"', "lastModified": "", "body": body, "latencyMs": 28, "error": ""}
                        if etag == '"cat-v1"' and not force:
                            return {"ok": True, "status": 304, "notModified": True, "etag": '"cat-v1"', "lastModified": "", "body": "", "latencyMs": 12, "error": ""}
                        return {"ok": True, "status": 200, "notModified": False, "etag": '"cat-v1"', "lastModified": "", "body": "{}", "latencyMs": 20, "error": ""}

                    with (
                        mock.patch.object(sniffer_engine, "_fetch_conditional", side_effect=fake_fetch),
                        mock.patch.object(discovery_engine, "_probe_single_model", return_value=(True, 200, 145, "OK")),
                    ):
                        r_base = sniffer_engine.run_fast_track(force=False, probe_new=True)
                        self.assertTrue(r_base["baselineSeeded"])
                        self.assertEqual(r_base["newEventsCount"], 0)

                        # 2nd sweep: new S-tier free model drops on OpenRouter + catalog hits 304 zero-overhead
                        r_delta = sniffer_engine.run_fast_track(force=False, probe_new=True)
                        self.assertFalse(r_delta["baselineSeeded"])
                        self.assertGreaterEqual(r_delta["hits304"], 4)
                        self.assertEqual(r_delta["newEventsCount"], 1)
                        hit = r_delta["newEvents"][0]
                        self.assertEqual(hit["kind"], "model_enrolled")
                        self.assertEqual(hit["modelId"], "deepseek/deepseek-v4.1-flash:free")

                        # Verify auto-merged into connected OpenRouter account
                        acc_after = pool_store.get_account_secret(aid)
                        self.assertIn("deepseek/deepseek-v4.1-flash:free", acc_after.get("models") or [])

                        # Verify SSE broker received the live `sniff_hit` event
                        seen_evts = []
                        while not q.empty():
                            seen_evts.append(q.get_nowait())
                        self.assertTrue(any(m.get("event") == "sniff_hit" and m["data"]["modelId"] == "deepseek/deepseek-v4.1-flash:free" for m in seen_evts))

                    # 2) Community Track bilingual pre-filter + Stage-2 `auto:free` AI extraction
                    self.assertFalse(sniffer_engine._prefilter_community_item({"title": "出号拼车低价代充 Claude API", "text": "免费送"} )[0])
                    self.assertTrue(sniffer_engine._prefilter_community_item({"title": "新发现一家免绑卡送100万Token的免费DeepSeek API公益站", "text": "https://api.demo-free.ai/v1", "region": "cn"})[0])

                    def fake_comm_fetch(url, etag="", last_modified="", force=False, timeout=11):
                        if "v2ex.com/api/topics/latest" in url:
                            body = json.dumps([
                                {"id": 99001, "title": "分享一个免绑卡送500万Token的免费DeepSeek API接口", "content": "直连 https://api.newhub.example/v1 支持 DeepSeek V4", "url": "https://www.v2ex.com/t/99001", "replies": 22},
                                {"id": 99002, "title": "拼车合租出号 Claude Pro", "content": "低价", "url": "https://www.v2ex.com/t/99002", "replies": 1},
                            ])
                            return {"ok": True, "status": 200, "notModified": False, "etag": '"v1"', "lastModified": "", "body": body, "latencyMs": 35, "error": ""}
                        return {"ok": True, "status": 304, "notModified": True, "etag": etag, "lastModified": "", "body": "", "latencyMs": 10, "error": ""}

                    fake_ai_resp = (
                        200,
                        {
                            "choices": [
                                {
                                    "message": {
                                        "content": json.dumps({
                                            "leads": [
                                                {
                                                    "index": 0,
                                                    "isRealFreeApi": True,
                                                    "providerName": "NewHub Free",
                                                    "officialUrl": "https://newhub.example",
                                                    "baseUrl": "https://api.newhub.example/v1",
                                                    "quotaSummary": "注册免绑卡送 500 万免费 Token",
                                                    "models": ["deepseek-v4-flash"],
                                                    "noCard": True,
                                                    "cnDirect": True,
                                                    "confidence": 88,
                                                    "reason": "明确提供免费 OpenAI 兼容额度",
                                                }
                                            ]
                                        }, ensure_ascii=False)
                                    }
                                }
                            ]
                        },
                    )
                    with (
                        mock.patch.object(sniffer_engine, "_fetch_conditional", side_effect=fake_comm_fetch),
                        mock.patch.object(gateway_engine, "route_chat_completion", return_value=fake_ai_resp),
                        mock.patch.object(sniffer_engine, "_probe_base_url_alive", return_value=True),
                    ):
                        r_comm = sniffer_engine.run_community_track(force=True, use_ai=True)
                        self.assertTrue(r_comm["aiExtracted"])
                        self.assertEqual(r_comm["newEventsCount"], 1)
                        lead = r_comm["newEvents"][0]
                        self.assertEqual(lead["kind"], "community_lead")
                        self.assertTrue(lead["aiVerified"])
                        self.assertTrue(lead["endpointAlive"])
                        self.assertGreaterEqual(lead["score"], 88)

                        # Test mark_all_read & dismiss actions
                        act_read = sniffer_engine.apply_event_action("mark_all_read")
                        self.assertEqual(act_read["status"]["summary"]["unreadCount"], 0)
                        act_dis = sniffer_engine.apply_event_action("dismiss", lead["id"])
                        self.assertTrue(act_dis["ok"])
                        self.assertFalse(any(e["id"] == lead["id"] for e in act_dis["status"]["events"]))
                finally:
                    sniffer_engine.unsubscribe(q)
        finally:
            pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH = orig_data, orig_pool, orig_settings
            pool_store.clear_caches()

    def test_sniffer_editor_free_quota_track_and_anti_noise_guards(self) -> None:
        # 1) Pre-filter keeps genuine AI editor free quota offers & rejects false positives / *2api bypass tools
        self.assertFalse(sniffer_engine._prefilter_editor_item({
            "title": "Cline v3.9.0",
            "text": "Bug-free sidebar layout fix. Feel free to open issues on GitHub.",
        })[0])
        self.assertFalse(sniffer_engine._prefilter_community_item({
            "title": "开源 cursor2api 无限续杯白嫖脚本",
            "text": "逆向反代免费额度",
        })[0])
        keep_ed, sc_ed, _, cat_ed = sniffer_engine._prefilter_community_item({
            "title": "Trae 国际版限免开放免费 Claude 额度",
            "text": "官方限时免费额度，无需绑卡",
            "region": "cn",
        })
        self.assertTrue(keep_ed)
        self.assertEqual(cat_ed, "editor")
        self.assertGreaterEqual(sc_ed, 74)

        # 2) Official Atom release parsing + ETag 304 + AI-verified editor_quota emission
        orig_data, orig_pool, orig_settings = pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH
        try:
            with tempfile.TemporaryDirectory() as td:
                pool_store.DATA_DIR = Path(td)
                pool_store.POOL_PATH = Path(td) / "pool.json"
                pool_store.SETTINGS_PATH = Path(td) / "settings.json"
                pool_store.clear_caches()
                pool_store._atomic_write(pool_store.POOL_PATH, {"schemaVersion": 1, "accounts": []})

                atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
                <feed xmlns="http://www.w3.org/2005/Atom">
                  <entry>
                    <id>tag:github.com,2008:Repository/1/v4.1.0</id>
                    <title>v4.1.0 Free Stealth Flagship Model</title>
                    <link href="https://github.com/cline/cline/releases/tag/v4.1.0"/>
                    <updated>2027-01-01T00:00:00Z</updated>
                    <content>Added limited-time free access to a new stealth frontier model with 0 credits cost.</content>
                  </entry>
                  <entry>
                    <id>tag:github.com,2008:Repository/1/v4.0.9</id>
                    <title>v4.0.9 Minor Fix</title>
                    <link href="https://github.com/cline/cline/releases/tag/v4.0.9"/>
                    <updated>2026-12-30T00:00:00Z</updated>
                    <content>Feel free to test bug-free scrolling.</content>
                  </entry>
                </feed>"""

                def fake_ed_fetch(url, etag="", last_modified="", force=False, timeout=11):
                    if etag == '"ed-v1"' and not force:
                        return {"ok": True, "status": 304, "notModified": True, "etag": '"ed-v1"', "lastModified": "", "body": "", "latencyMs": 10, "error": ""}
                    if "cline/cline" in url:
                        return {"ok": True, "status": 200, "notModified": False, "etag": '"ed-v1"', "lastModified": "", "body": atom_xml, "latencyMs": 32, "error": ""}
                    return {"ok": True, "status": 304, "notModified": True, "etag": '"ed-v1"', "lastModified": "", "body": "", "latencyMs": 10, "error": ""}

                fake_ai = (
                    200,
                    {
                        "choices": [{
                            "message": {
                                "content": json.dumps({
                                    "leads": [{
                                        "index": 0,
                                        "isRealFreeApi": True,
                                        "category": "editor",
                                        "providerName": "Cline",
                                        "officialUrl": "https://github.com/cline/cline/releases/tag/v4.1.0",
                                        "baseUrl": "",
                                        "quotaSummary": "限时 0 积分免费开放新旗舰模型",
                                        "models": ["stealth-frontier"],
                                        "noCard": True,
                                        "cnDirect": False,
                                        "confidence": 90,
                                        "reason": "官方发布限时免费模型",
                                    }]
                                }, ensure_ascii=False)
                            }
                        }]
                    },
                )
                with (
                    mock.patch.object(sniffer_engine, "_fetch_conditional", side_effect=fake_ed_fetch),
                    mock.patch.object(gateway_engine, "route_chat_completion", return_value=fake_ai),
                ):
                    r1 = sniffer_engine.run_editor_track(force=True, use_ai=True)
                    self.assertTrue(r1["aiExtracted"])
                    self.assertEqual(r1["newEventsCount"], 1)
                    ev = r1["newEvents"][0]
                    self.assertEqual(ev["kind"], "editor_quota")
                    self.assertEqual(ev["track"], "editor")
                    self.assertEqual(ev["providerName"], "Cline")
                    self.assertEqual(ev["baseUrl"], "")

                    # Second run honors ETag 304 across all 10 editor sources
                    r2 = sniffer_engine.run_editor_track(force=False, use_ai=True)
                    self.assertEqual(r2["hits304"], len(sniffer_engine.EDITOR_SOURCES))
                    self.assertEqual(r2["newEventsCount"], 0)
        finally:
            pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH = orig_data, orig_pool, orig_settings
            pool_store.clear_caches()

    def test_token_estimation_for_accounts_summary_and_sniffer_text(self) -> None:
        # 1) Compact Chinese token formatter
        self.assertEqual(pool_store.format_tokens_zh(850), "850")
        self.assertEqual(pool_store.format_tokens_zh(8_500), "8.5K")
        self.assertEqual(pool_store.format_tokens_zh(25_000), "2.5万")
        self.assertEqual(pool_store.format_tokens_zh(4_170_000), "417万")
        self.assertEqual(pool_store.format_tokens_zh(120_000_000), "1.2亿")

        # 2) Account-level token estimation (official grants + daily limits + safe fallback)
        ds = pool_store.estimate_account_tokens(
            {"providerId": "dashscope", "models": ["qwen-a", "qwen-b", "qwen-c"], "dailyLimit": 2000, "usedToday": 10, "totalTokens": 500_000},
            avg_tokens_per_call=2000,
        )
        self.assertEqual(ds["quotaMode"], "tokens")
        self.assertEqual(ds["estDailyTokens"], 3_000_000)
        self.assertEqual(ds["estRemainingTokens"], 2_500_000)
        self.assertEqual(ds["estRemainingTokensLabel"], "250万 Tok")
        self.assertTrue(ds["tokenExact"])

        # DashScope fallback when historical totalTokens exceeds current listed models' raw grant
        ds_hist = pool_store.estimate_account_tokens(
            {"providerId": "dashscope", "models": ["qwen-a"], "dailyLimit": 2000, "usedToday": 10, "totalTokens": 6_000_000},
            avg_tokens_per_call=2000,
        )
        self.assertEqual(ds_hist["quotaMode"], "tokens")
        self.assertEqual(ds_hist["estRemainingTokens"], 1990 * 2000)
        self.assertFalse(ds_hist["tokenExact"])

        va = pool_store.estimate_account_tokens(
            {"providerId": "vaaya", "dailyLimit": 500, "usedToday": 0, "tokensToday": 40_000},
            avg_tokens_per_call=2000,
        )
        self.assertEqual(va["quotaMode"], "tokens")
        self.assertEqual(va["estRemainingTokens"], 160_000)
        self.assertEqual(va["estRemainingTokensLabel"], "16万 Tok")

        ms = pool_store.estimate_account_tokens(
            {"providerId": "modelscope", "dailyLimit": 2000, "usedToday": 100},
            avg_tokens_per_call=2000,
        )
        self.assertEqual(ms["quotaMode"], "calls")
        self.assertEqual(ms["estRemainingTokens"], 3_800_000)
        self.assertEqual(ms["estRemainingTokensLabel"], "≈ 380万 Tok")

        # 3) Sniffer text -> Token estimator (CN/EN tokens, USD/CNY credits, editor vs API requests + noise guards)
        self.assertEqual(pool_store.estimate_tokens_from_text("注册送 100万 token 免费体验")["estTokensLabel"], "100万 Tok")
        self.assertEqual(pool_store.estimate_tokens_from_text("Free 500K tokens daily")["estTokensLabel"], "50万 Tok")
        self.assertEqual(pool_store.estimate_tokens_from_text("New accounts get $5 free credits")["estTokensLabel"], "≈ 250万 Tok")
        self.assertEqual(pool_store.estimate_tokens_from_text("白嫖 $1,250 额度！新账号免费")["estTokensLabel"], "≈ 6.25亿 Tok")
        self.assertEqual(pool_store.estimate_tokens_from_text("新人领免费 ¥16 体验金")["estTokensLabel"], "≈ 800万 Tok")
        self.assertEqual(pool_store.estimate_tokens_from_text("500 fast requests free per month", category="editor")["estTokensLabel"], "≈ 750万 Tok")
        self.assertEqual(pool_store.estimate_tokens_from_text("1,000 requests/day free", category="api")["estTokensLabel"], "≈ 200万 Tok")
        # Guard against retail/VPS prices & astronomical historical stats
        self.assertEqual(pool_store.estimate_tokens_from_text("COX家宽发车 ¥35/月 拼车")["estTokensLabel"], "")
        self.assertEqual(pool_store.estimate_tokens_from_text("iOS 应用原价 ¥48 限免")["estTokensLabel"], "")
        self.assertEqual(pool_store.estimate_tokens_from_text("开源产品 1 年消耗 978 亿 token")["estTokensLabel"], "")

        # 4) sniffer_engine.record_event auto-populates estTokensLabel from summary/title
        orig_data, orig_pool, orig_settings = pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH
        try:
            with tempfile.TemporaryDirectory() as td:
                pool_store.DATA_DIR = Path(td)
                pool_store.POOL_PATH = Path(td) / "pool.json"
                pool_store.SETTINGS_PATH = Path(td) / "settings.json"
                pool_store.clear_caches()
                ev = sniffer_engine.record_event(
                    kind="editor_quota",
                    track="editor",
                    source_id="editor_test",
                    source_name="Test Editor",
                    title="Test IDE Free Plan",
                    summary="Monthly 500 fast requests included free",
                    score=85,
                    dedup_key="test:tok:1",
                )
                self.assertIsNotNone(ev)
                self.assertEqual(ev["estTokensLabel"], "≈ 750万 Tok")
        finally:
            pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH = orig_data, orig_pool, orig_settings
            pool_store.clear_caches()

    def test_agent_quotas_dedup_sniffer_enroll_and_analytics_export(self) -> None:
        orig_data, orig_pool, orig_settings, orig_logs, orig_custom = (
            pool_store.DATA_DIR,
            pool_store.POOL_PATH,
            pool_store.SETTINGS_PATH,
            pool_store.LOGS_PATH,
            pool_store.CUSTOM_PROVIDERS_DIR,
        )
        try:
            with tempfile.TemporaryDirectory() as td:
                td_p = Path(td)
                pool_store.DATA_DIR = td_p / "data"
                pool_store.POOL_PATH = pool_store.DATA_DIR / "pool.json"
                pool_store.SETTINGS_PATH = pool_store.DATA_DIR / "settings.json"
                pool_store.LOGS_PATH = pool_store.DATA_DIR / "request-logs.jsonl"
                pool_store.CUSTOM_PROVIDERS_DIR = td_p / "custom.d"
                pool_store.DATA_DIR.mkdir(parents=True, exist_ok=True)
                pool_store.CUSTOM_PROVIDERS_DIR.mkdir(parents=True, exist_ok=True)
                pool_store._atomic_write(pool_store.POOL_PATH, {"schemaVersion": 1, "accounts": []})
                pool_store.clear_caches()

                # 1) Put opencode-zen LIVE in API pool -> agent_opencode must be deduplicated (counted=False)
                pool_store.upsert_account({
                    "providerId": "opencode-zen",
                    "apiKey": "no-key",
                    "defaultModel": "big-pickle",
                    "models": ["big-pickle"],
                    "lastStatus": "healthy",
                    "inPool": True,
                })
                fake_installed = {
                    "agent_antigravity": True,
                    "agent_qoder": True,
                    "agent_opencode": True,
                    "agent_cursor": False,
                }
                with mock.patch.object(agent_quotas, "_scan_installed_map", return_value=fake_installed):
                    ag = agent_quotas.list_agent_quotas()
                    by_id = {x["id"]: x for x in ag["items"]}
                    self.assertTrue(by_id["agent_opencode"]["dedupInApiPool"])
                    self.assertFalse(by_id["agent_opencode"]["counted"])
                    self.assertTrue(by_id["agent_antigravity"]["counted"])
                    self.assertTrue(by_id["agent_qoder"]["counted"])
                    # 3,000,000 + 2,000,000 = 5,000,000 (excluding deduplicated opencode)
                    self.assertEqual(ag["summary"]["agentPoolTokens"], 5_000_000)

                    # Custom upsert + sniffer editor enrollment + delete
                    ag2 = agent_quotas.upsert_agent_quota({"name": "My Local Agent", "estTokens": 1_200_000, "quotaNote": "test"})
                    self.assertEqual(ag2["summary"]["agentPoolTokens"], 6_200_000)
                    ag3 = agent_quotas.enroll_from_sniffer_event({
                        "providerName": "Kilo IDE",
                        "title": "Kilo Free 100万 token",
                        "summary": "Official free 100万 token grant",
                        "estTokens": 1_000_000,
                        "dedupKey": "editor:kilo:free1",
                    })
                    self.assertEqual(ag3["summary"]["agentPoolTokens"], 7_200_000)
                    custom_id = next(x["id"] for x in ag3["items"] if x["name"] == "My Local Agent")
                    ag4 = agent_quotas.delete_agent_quota(custom_id)
                    self.assertEqual(ag4["summary"]["agentPoolTokens"], 6_000_000)

                    # Combined summary merges API + Agent tokens cleanly
                    ps = pool_store.compute_pool_summary()
                    self.assertEqual(ps["agentPoolTokens"], 6_000_000)
                    self.assertGreaterEqual(ps["combinedTokenRemaining"], 6_000_000)

                # 2) Analytics aggregation + download tracking + sanitized CSV/JSON/MD exports
                today_str = pool_store.iso_now()
                pool_store.LOGS_PATH.write_text(
                    "\n".join([
                        json.dumps({
                            "ts": today_str,
                            "ok": True,
                            "status": 200,
                            "providerId": "groq",
                            "actualModel": "llama-3.3-70b-versatile",
                            "requestedModel": "auto:free",
                            "promptTokens": 400,
                            "completionTokens": 600,
                            "totalTokens": 1000,
                            "latencyMs": 320,
                            "failoverCount": 1,
                            "source": "gateway",
                            "client": "Cursor",
                        }),
                        json.dumps({
                            "ts": today_str,
                            "ok": False,
                            "status": 429,
                            "providerId": "groq",
                            "actualModel": "llama-3.3-70b-versatile",
                            "requestedModel": "auto:free",
                            "totalTokens": 0,
                            "latencyMs": 150,
                            "source": "gateway",
                            "client": "Claude Code",
                        }),
                    ]) + "\n",
                    encoding="utf-8",
                )
                with mock.patch.object(analytics_engine, "fetch_github_release_downloads", return_value={"ok": True, "totalDownloads": 10, "latestTag": "v1.3.0", "assets": [], "fetchedAt": today_str}):
                    ov = analytics_engine.compute_call_analytics(days=7, include_github=True)
                    self.assertEqual(ov["summary"]["totalCalls"], 2)
                    self.assertEqual(ov["summary"]["okCalls"], 1)
                    self.assertEqual(ov["summary"]["totalTokens"], 1000)
                    self.assertEqual(ov["summary"]["failoverRescues"], 1)
                    self.assertEqual(ov["downloads"]["githubReleaseDownloads"], 10)
                    self.assertTrue(any(c["client"] == "Cursor" for c in ov["byClient"]))

                    csv_b, csv_ct, csv_fn = analytics_engine.export_call_stats(fmt="csv", days=7)
                    self.assertTrue(csv_b.startswith(b"\xef\xbb\xbf"))
                    self.assertIn("text/csv", csv_ct)
                    self.assertTrue(csv_fn.endswith(".csv"))
                    self.assertIn("llama-3.3-70b-versatile", csv_b.decode("utf-8"))

                    json_b, _, json_fn = analytics_engine.export_call_stats(fmt="json", days=7)
                    self.assertTrue(json_fn.endswith(".json"))
                    self.assertEqual(json.loads(json_b.decode("utf-8"))["summary"]["totalCalls"], 2)

                    md_b, _, md_fn = analytics_engine.export_call_stats(fmt="md", days=7)
                    self.assertTrue(md_fn.endswith(".md"))
                    self.assertIn("平台调用排行", md_b.decode("utf-8"))
                    dl_after = analytics_engine.get_download_stats(fetch_github=False)
                    self.assertEqual(dl_after["localExportDownloads"], 3)

                # 3) Sniffer community keyless auto-enroll guardrails & success path
                self.assertEqual(
                    sniffer_engine._try_auto_enroll_keyless_lead(
                        provider_name="Local Evil",
                        base_url="http://127.0.0.1:8080/v1",
                        official_url="http://127.0.0.1",
                        summary="test",
                    ),
                    "",
                )
                with (
                    mock.patch.object(
                        sniffer_engine,
                        "_fetch_conditional",
                        return_value={"ok": True, "status": 200, "body": json.dumps({"data": [{"id": "deepseek-v4.1-flash-free"}]})},
                    ),
                    mock.patch.object(discovery_engine, "_probe_single_model", return_value=(True, 200, 380, "OK")),
                ):
                    pid = sniffer_engine._try_auto_enroll_keyless_lead(
                        provider_name="AutoSniff Cloud",
                        base_url="https://free-api.autosniff.example/v1",
                        official_url="https://autosniff.example/",
                        summary="Keyless free API",
                        models=["deepseek-v4.1-flash-free"],
                        cn_direct=False,
                    )
                    self.assertEqual(pid, "autosniff-cloud")
                    self.assertTrue((pool_store.CUSTOM_PROVIDERS_DIR / f"sniff-{pid}.json").is_file())
                    accs = {a["providerId"]: a for a in pool_store.load_pool_raw()["accounts"]}
                    self.assertIn(pid, accs)
                    self.assertEqual(accs[pid]["apiKey"], "no-key")
                    pool_store.PROVIDER_PRESETS[:] = [x for x in pool_store.PROVIDER_PRESETS if x["providerId"] != pid]
                    pool_store.PRESET_BY_ID.pop(pid, None)
        finally:
            pool_store.DATA_DIR, pool_store.POOL_PATH, pool_store.SETTINGS_PATH, pool_store.LOGS_PATH, pool_store.CUSTOM_PROVIDERS_DIR = (
                orig_data, orig_pool, orig_settings, orig_logs, orig_custom
            )
            pool_store.clear_caches()


if __name__ == "__main__":
    unittest.main()
