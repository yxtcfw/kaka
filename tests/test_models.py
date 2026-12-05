"""模型底座单测（批次 M1）：注册表 / 协议 / mock 白名单 / 围栏 JSON /
指纹与多 key / 错误分级 / 轮换冷却跨供应商 / dry-run 零写盘。

全部零网络：HTTP 用 fetch_fn 注入桩，密钥用 env 注入，状态写临时目录。
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from models import (MODEL_FIELDS, REGISTRY, ModelError, OpenRouterModel,  # noqa: E402
                    available, fingerprint, generate, get_model, llm_status,
                    load_keys, missing_methods, parse_json_content, register_model)
from models.keypad import (COOLDOWN_SEC, Keypad, classify_error, empty_state,
                           load_state, state_path_for)
from models.mock import FORBIDDEN_FIELDS, MockModel, default_bundle

TZ8 = timezone(timedelta(hours=8))


def _cfg(*providers, default=None, cooldown=COOLDOWN_SEC):
    return {
        "schemaVersion": "model.config/v1",
        "defaultProvider": default or providers[0]["id"],
        "maxCallsPerRun": 1,
        "cooldownSec": cooldown,
        "providers": list(providers),
    }


def _provider(pid, models=("m1",), env="TEST_API_KEYS", requires_key=True):
    return {"id": pid, "enabled": True, "requiresKey": requires_key,
            "keysEnv": env, "models": list(models),
            "timeoutSec": 30, "maxTokens": 1000}


def _factory(calls, fail_keys=(), fail_models=(), status=401, code=None,
             body="invalid api key", provider_name="scripted"):
    class Scripted:
        def __init__(self, api_key=None, model=None, config=None, **_kw):
            self.api_key, self.model = api_key, model

        def complete(self, messages, schema=None, max_tokens=None):
            calls.append((self.model, self.api_key))
            if self.model in fail_models:
                raise ModelError("model down", status=500, body="internal error")
            if self.api_key in fail_keys:
                raise ModelError("bad key", status=status, body=body,
                                 code=code or f"http_{status}")
            return {"title": "ok"}, {"provider": provider_name, "model": self.model}

    return Scripted


class _Env:
    """临时注入 env 变量，退出时精确还原。"""

    def __init__(self, **kw):
        self.kw = {k: str(v) for k, v in kw.items()}

    def __enter__(self):
        self.old = {k: os.environ.get(k) for k in self.kw}
        os.environ.update(self.kw)
        return self

    def __exit__(self, *_exc):
        for key, value in self.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class _TmpRoot:
    def __enter__(self):
        self.d = tempfile.TemporaryDirectory()
        return Path(self.d.name)

    def __exit__(self, *_exc):
        self.d.cleanup()


class _FakeResponse:
    """fetch_fn 注入桩：模拟 urllib 响应上下文管理器。"""

    def __init__(self, payload, status=200):
        self._raw = json.dumps(payload).encode("utf-8") if isinstance(payload, dict) else payload
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def read(self):
        return self._raw


class TestRegistry(unittest.TestCase):
    def test_builtin_providers_registered(self):
        for name in ("mock", "openrouter", "deepseek", "dashscope"):
            self.assertIn(name, available())

    def test_unknown_provider_raises(self):
        with self.assertRaises(KeyError) as ctx:
            get_model("nope")
        self.assertIn("未登记", str(ctx.exception))

    def test_registry_is_dict_of_callables(self):
        for name, factory in REGISTRY.items():
            self.assertTrue(callable(factory), name)

    def test_register_model_override(self):
        old = REGISTRY.get("custom-x")
        try:
            class X:
                def complete(self, *a, **k):
                    return {}, {}
            register_model("custom-x", X)
            self.assertIsInstance(get_model("custom-x"), X)
        finally:
            if old is None:
                REGISTRY.pop("custom-x", None)
            else:
                REGISTRY["custom-x"] = old


class TestProtocol(unittest.TestCase):
    def test_mock_implements_protocol(self):
        self.assertEqual(missing_methods(MockModel()), [])

    def test_missing_methods_detects_broken_plugin(self):
        class Broken:
            pass
        self.assertEqual(missing_methods(Broken()), ["complete"])


class TestMockModel(unittest.TestCase):
    def test_returns_only_model_fields(self):
        data, meta = MockModel().complete([])
        self.assertTrue(set(data) <= set(MODEL_FIELDS))
        for key in FORBIDDEN_FIELDS:
            self.assertNotIn(key, data)
        self.assertTrue(meta["mock"])

    def test_deterministic(self):
        a, _ = MockModel().complete([])
        b, _ = MockModel().complete([])
        self.assertEqual(a, b)

    def test_default_bundle_has_proposal_shape(self):
        self.assertIn("newNodes", default_bundle())
        self.assertIn("note", default_bundle())

    def test_article_schema_returns_article_fields(self):
        schema = {"properties": {"title": {}, "body": {}, "cardDesc": {}}}
        data, meta = MockModel().complete([], schema=schema)
        self.assertTrue({"title", "body", "cardDesc"} <= set(data))
        self.assertNotIn("newNodes", data)
        self.assertGreaterEqual(len(str(data["body"])), 500)
        self.assertLessEqual(len(str(data["cardDesc"])), 60)
        for key in FORBIDDEN_FIELDS:
            self.assertNotIn(key, data)
        self.assertTrue(meta["mock"])

    def test_custom_data_drops_forbidden(self):
        payload = dict(default_bundle())
        payload["id"] = "nope"
        payload["byline"] = "nope"
        data, _ = MockModel(data=payload).complete([])
        self.assertNotIn("id", data)
        self.assertNotIn("byline", data)

    def test_no_key_fingerprint(self):
        _, meta = MockModel().complete([])
        self.assertIsNone(meta["usedKeyFingerprint"])


class TestParseJsonContent(unittest.TestCase):
    def test_plain_json(self):
        self.assertEqual(parse_json_content('{"a": 1}'), {"a": 1})

    def test_fenced_json(self):
        text = '好的：\n```json\n{"a": 2}\n```\n以上。'
        self.assertEqual(parse_json_content(text), {"a": 2})

    def test_json_with_prose_around(self):
        self.assertEqual(parse_json_content('说明 {"a": 3} 结束'), {"a": 3})

    def test_dict_passthrough(self):
        self.assertEqual(parse_json_content({"a": 4}), {"a": 4})

    def test_empty_raises_model_error(self):
        with self.assertRaises(ModelError) as ctx:
            parse_json_content("   ")
        self.assertEqual(ctx.exception.code, "empty_content")

    def test_non_json_raises_model_error(self):
        with self.assertRaises(ModelError) as ctx:
            parse_json_content("这不是 JSON")
        self.assertEqual(ctx.exception.code, "bad_json")


class TestFingerprintAndKeys(unittest.TestCase):
    def test_fingerprint_is_8_hex(self):
        fp = fingerprint("sk-or-v1-abcdefghijklmnop")
        self.assertEqual(len(fp), 8)
        self.assertTrue(all(c in "0123456789abcdef" for c in fp))

    def test_empty_fingerprint(self):
        self.assertIsNone(fingerprint(""))
        self.assertIsNone(fingerprint(None))

    def test_load_keys_json_array(self):
        with _Env(TEST_API_KEYS='["a", "b", "a"]'):
            self.assertEqual(load_keys("TEST_API_KEYS"), ["a", "b"])

    def test_load_keys_comma_newline_and_dedupe(self):
        with _Env(TEST_API_KEYS="a, b\nc;d,a"):
            self.assertEqual(load_keys("TEST_API_KEYS"), ["a", "b", "c", "d"])

    def test_load_keys_legacy_singular(self):
        with _Env(TEST_API_KEY="single"):
            self.assertEqual(load_keys("TEST_API_KEYS"), ["single"])

    def test_load_keys_empty(self):
        with _Env(TEST_API_KEYS=""):
            self.assertEqual(load_keys("TEST_API_KEYS"), [])

    def test_llm_status_no_plaintext(self):
        with _Env(TEST_API_KEYS="secret-value"):
            # llm_status 只读内置供应商名；自定义 env 不在映射内，返回空且无明文。
            st = llm_status("openrouter", env={"OPENROUTER_API_KEYS": "secret-value"})
            self.assertEqual(st["keys"], 1)
            self.assertNotIn("secret-value", json.dumps(st, ensure_ascii=False))
            self.assertEqual(len(st["fingerprint"][0]), 8)


class TestClassify(unittest.TestCase):
    def test_auth_and_quota_are_key_level(self):
        self.assertEqual(classify_error(401, "", "http_401"), "key")
        self.assertEqual(classify_error(429, "", "http_429"), "key")
        self.assertEqual(classify_error(None, "quota exceeded", ""), "key")
        self.assertEqual(classify_error(200, "余额不足", "provider_error"), "key")

    def test_model_and_network_are_model_level(self):
        self.assertEqual(classify_error(500, "", "http_500"), "model")
        self.assertEqual(classify_error(404, "", "http_404"), "model")
        self.assertEqual(classify_error(None, "", "timeout"), "model")
        self.assertEqual(classify_error(None, "", "network"), "model")

    def test_model_hint_wins_over_status(self):
        self.assertEqual(classify_error(401, "model not found", "http_401"), "model")

    def test_unknown_defaults_to_model(self):
        self.assertEqual(classify_error(418, "something odd", "x"), "model")


class TestRotation(unittest.TestCase):
    def test_first_key_401_switches_to_second_and_cools_first(self):
        calls, env = [], {"TEST_API_KEYS": "key1,key2"}
        with _TmpRoot() as root:
            out = generate([{"role": "user", "content": "hi"}],
                           _cfg(_provider("p1", env="TEST_API_KEYS")),
                           env=env, root=root,
                           extra_models={"p1": _factory(calls, fail_keys={"key1"})})
            self.assertTrue(out["ok"])
            self.assertEqual([k for _, k in calls], ["key1", "key2"])
            state = load_state(root / "data" / "model_state.json")
            self.assertIn(fingerprint("key1"), state["keys"])
            self.assertFalse(any("key1" in json.dumps(state) for _ in [0]))

    def test_cooled_key_is_skipped(self):
        calls = []
        clock = lambda: datetime(2026, 11, 29, tzinfo=TZ8)
        with _TmpRoot() as root:
            cfg = _cfg(_provider("p1", env="TEST_API_KEYS"))
            first = generate([], cfg, env={"TEST_API_KEYS": "bad,good"},
                             root=root, clock=clock,
                             extra_models={"p1": _factory(calls, fail_keys={"bad"})})
            self.assertTrue(first["ok"])
            calls.clear()
            second = generate([], cfg, env={"TEST_API_KEYS": "bad,good"},
                              root=root, clock=clock,
                              extra_models={"p1": _factory(calls)})
            self.assertTrue(second["ok"])
            self.assertEqual([k for _, k in calls], ["good"])

    def test_all_keys_cooled_falls_back_to_next_provider(self):
        calls = []
        cfg = _cfg(_provider("p1", env="A_KEYS"), _provider("p2", env="B_KEYS"),
                   default="p1")
        with _TmpRoot() as root:
            out = generate([], cfg,
                           env={"A_KEYS": "a1", "B_KEYS": "b1"}, root=root,
                           extra_models={"p1": _factory(calls, fail_keys={"a1"}),
                                         "p2": _factory(calls, provider_name="p2")})
            self.assertTrue(out["ok"])
            self.assertEqual(out["meta"]["provider"], "p2")
            self.assertIn(("m1", "b1"), calls)

    def test_all_providers_fail_returns_model_unavailable(self):
        calls = []
        cfg = _cfg(_provider("p1", env="A_KEYS"), _provider("p2", env="B_KEYS"),
                   default="p1")
        with _TmpRoot() as root:
            out = generate([], cfg,
                           env={"A_KEYS": "a1", "B_KEYS": "b1"}, root=root,
                           extra_models={"p1": _factory(calls, fail_keys={"a1"}),
                                         "p2": _factory(calls, fail_keys={"b1"})})
            self.assertFalse(out["ok"])
            self.assertEqual(out["error"], "model_unavailable")
            self.assertTrue(out["attempts"])

    def test_model_error_switches_model_not_key(self):
        calls = []
        with _TmpRoot() as root:
            out = generate([], _cfg(_provider("p1", models=("m1", "m2"), env="TEST_API_KEYS")),
                           env={"TEST_API_KEYS": "key1"}, root=root,
                           extra_models={"p1": _factory(calls, fail_models={"m1"})})
            self.assertTrue(out["ok"])
            self.assertEqual([m for m, _ in calls], ["m1", "m2"])

    def test_empty_content_falls_back_to_next_model(self):
        """empty_content 是 model 级错误：首个模型返回空正文时自动换下一个模型。

        这是云端自动创作的关键防线——单模型配置下 empty_content 会直接
        model_unavailable，导致当天零创作。
        """
        calls = []

        def _empty_first_factory(_calls):
            class Scripted:
                def __init__(self, api_key=None, model=None, config=None, **_kw):
                    self.api_key, self.model = api_key, model

                def complete(self, messages, schema=None, max_tokens=None):
                    _calls.append(self.model)
                    if self.model == "m-empty":
                        raise ModelError("empty model content", code="empty_content", kind="model")
                    return {"title": "ok"}, {"provider": "scripted", "model": self.model}

            return Scripted

        with _TmpRoot() as root:
            out = generate([], _cfg(_provider("p1", models=("m-empty", "m-good"),
                                              env="TEST_API_KEYS")),
                           env={"TEST_API_KEYS": "key1"}, root=root,
                           extra_models={"p1": _empty_first_factory(calls)})
            self.assertTrue(out["ok"], out)
            self.assertEqual(calls, ["m-empty", "m-good"])
            self.assertEqual(out["meta"]["model"], "m-good")
            self.assertIn("empty_content", json.dumps(out["meta"]["attempts"]))

    def test_empty_content_single_model_yields_unavailable(self):
        """回归防线：单模型配置下 empty_content 确实失败，证明双模型配置是必要的。"""
        calls = []

        def _always_empty(_calls):
            class Scripted:
                def __init__(self, api_key=None, model=None, config=None, **_kw):
                    self.model = model

                def complete(self, messages, schema=None, max_tokens=None):
                    _calls.append(self.model)
                    raise ModelError("empty model content", code="empty_content", kind="model")

            return Scripted

        with _TmpRoot() as root:
            out = generate([], _cfg(_provider("p1", models=("m-only",), env="TEST_API_KEYS")),
                           env={"TEST_API_KEYS": "key1"}, root=root,
                           extra_models={"p1": _always_empty(calls)})
            self.assertFalse(out["ok"])
            self.assertEqual(out["error"], "model_unavailable")
            self.assertEqual(calls, ["m-only"])

    def test_missing_keys_skips_provider(self):
        calls = []
        with _TmpRoot() as root:
            out = generate([], _cfg(_provider("p1", env="TEST_API_KEYS")),
                           env={}, root=root,
                           extra_models={"p1": _factory(calls)})
            self.assertFalse(out["ok"])
            self.assertEqual(calls, [])
            self.assertIn("no_key", json.dumps(out["attempts"]))

    def test_default_mock_zero_network_zero_key(self):
        with _TmpRoot() as root:
            out = generate([], _cfg(_provider("mock", env="NOPE", requires_key=False)),
                           env={}, root=root, forced_provider=None)
            # defaultProvider=mock，requiresKey=false → 走 [None] key + 注册表 mock
            self.assertTrue(out["ok"])
            self.assertTrue(out["meta"].get("mock"))

    def test_forced_mock_uses_registry(self):
        with _TmpRoot() as root:
            out = generate([], _cfg(_provider("p1", env="A_KEYS"), default="p1"),
                           env={}, root=root, forced_provider="mock")
            self.assertTrue(out["ok"])
            self.assertEqual(out["meta"]["provider"], "mock")

    def test_dry_run_writes_nothing(self):
        with _TmpRoot() as root:
            out = generate([], _cfg(_provider("p1", env="TEST_API_KEYS")),
                           env={"TEST_API_KEYS": "key1"}, root=root, dry_run=True,
                           extra_models={"p1": _factory([])})
            self.assertTrue(out["ok"])
            self.assertFalse((root / "data" / "model_state.json").exists())

    def test_persist_state_false_writes_nothing(self):
        with _TmpRoot() as root:
            generate([], _cfg(_provider("p1", env="TEST_API_KEYS")),
                     env={"TEST_API_KEYS": "key1"}, root=root, persist_state=False,
                     extra_models={"p1": _factory([])})
            self.assertFalse((root / "data" / "model_state.json").exists())

    def test_no_root_never_writes_real_repo(self):
        # 无 root 且无 state_path → 不落盘，不碰真实仓库
        out = generate([], _cfg(_provider("p1", env="TEST_API_KEYS")),
                       env={"TEST_API_KEYS": "key1"}, root=None,
                       extra_models={"p1": _factory([])})
        self.assertTrue(out["ok"])

    def test_cooldown_is_fifteen_minutes_with_injected_clock(self):
        t0 = datetime(2026, 11, 29, 0, 0, tzinfo=TZ8)
        kp = Keypad(clock=lambda: t0)
        fp = kp.cool("secret-key", "p1", "http_401")
        until = datetime.fromisoformat(kp.state["keys"][fp]["cooldownUntil"])
        self.assertEqual(until - t0, timedelta(seconds=COOLDOWN_SEC))
        self.assertNotIn("secret-key", json.dumps(kp.state))

    def test_rate_limit_cooldown_is_short(self):
        from models.keypad import RATE_LIMIT_COOLDOWN_SEC
        t0 = datetime(2026, 11, 29, 0, 0, tzinfo=TZ8)
        kp = Keypad(clock=lambda: t0)
        fp = kp.cool("secret-key", "p1", "http_429")
        until = datetime.fromisoformat(kp.state["keys"][fp]["cooldownUntil"])
        self.assertEqual(until - t0, timedelta(seconds=RATE_LIMIT_COOLDOWN_SEC))
        self.assertLess(RATE_LIMIT_COOLDOWN_SEC, COOLDOWN_SEC)

    def test_expired_cooldown_is_available_again(self):
        t0 = datetime(2026, 11, 29, 0, 0, tzinfo=TZ8)
        kp = Keypad(clock=lambda: t0)
        kp.cool("key1", "p1")
        # key1 冷却被跳过，key2 未冷却保留
        self.assertEqual(kp.pick(["key1", "key2"]), ["key2"])
        kp.clock = lambda: t0 + timedelta(seconds=COOLDOWN_SEC + 1)
        self.assertEqual(kp.pick(["key1", "key2"]), ["key1", "key2"])

    def test_state_path_derived_from_root(self):
        self.assertEqual(state_path_for(Path("/tmp/x")), Path("/tmp/x") / "data" / "model_state.json")
        self.assertEqual(state_path_for(None), None)
        self.assertEqual(state_path_for(None, "/tmp/y.json"), Path("/tmp/y.json"))


class TestOpenAICompat(unittest.TestCase):
    def test_default_endpoint_and_payload(self):
        m = OpenRouterModel(api_key="k", model="openrouter/free",
                            config={"models": ["openrouter/free"], "timeoutSec": 30,
                                    "maxTokens": 1234})
        self.assertEqual(m.endpoint(), "https://openrouter.ai/api/v1/chat/completions")
        payload = m.payload([{"role": "user", "content": "hi"}], schema={"a": 1})
        self.assertEqual(payload["model"], "openrouter/free")
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(payload["max_tokens"], 1234)

    def test_structured_outputs_uses_json_schema(self):
        m = OpenRouterModel(api_key="k", config={
            "models": ["openrouter/free"], "structuredOutputs": True,
            "schemaName": "article_bundle",
        })
        payload = m.payload([], schema={"type": "object", "properties": {}})
        rf = payload["response_format"]
        self.assertEqual(rf["type"], "json_schema")
        self.assertEqual(rf["json_schema"]["name"], "article_bundle")
        self.assertTrue(rf["json_schema"]["strict"])
        self.assertEqual(payload["provider"], {"require_parameters": True})

    def test_success_parses_content(self):
        fake = _FakeResponse({"choices": [{"message": {"content": '{"a": 1}'}}],
                              "model": "actual-model", "usage": {"total_tokens": 5}})
        m = OpenRouterModel(api_key="k", model="openrouter/free",
                            fetch_fn=lambda *a, **k: fake)
        data, meta = m.complete([])
        self.assertEqual(data, {"a": 1})
        self.assertEqual(meta["model"], "actual-model")
        self.assertEqual(meta["usage"], {"total_tokens": 5})

    def test_http_error_becomes_model_error(self):
        def raise_http(*a, **k):
            raise urllib.error.HTTPError("url", 401, "Unauthorized", {}, io.BytesIO(b"bad key"))
        m = OpenRouterModel(api_key="k", fetch_fn=raise_http)
        with self.assertRaises(ModelError) as ctx:
            m.complete([])
        self.assertEqual(ctx.exception.status, 401)
        self.assertEqual(classify_error(ctx.exception.status, ctx.exception.body,
                                        ctx.exception.code), "key")

    def test_missing_choices_raises(self):
        fake = _FakeResponse({"choices": []})
        m = OpenRouterModel(api_key="k", fetch_fn=lambda *a, **k: fake)
        with self.assertRaises(ModelError) as ctx:
            m.complete([])
        self.assertEqual(ctx.exception.code, "bad_provider_response")

    def test_provider_error_payload_raises(self):
        fake = _FakeResponse({"error": {"message": "quota exceeded"}})
        m = OpenRouterModel(api_key="k", fetch_fn=lambda *a, **k: fake)
        with self.assertRaises(ModelError) as ctx:
            m.complete([])
        self.assertEqual(ctx.exception.code, "provider_error")

    def test_json_mode_off_omits_response_format(self):
        m = OpenRouterModel(api_key="k", config={"jsonMode": False})
        self.assertNotIn("response_format", m.payload([], schema={"a": 1}))


class TestRealModelConfig(unittest.TestCase):
    def test_openrouter_keeps_primary_and_fallback_models(self):
        """empty_content 会换下一个模型：配置必须至少两个模型，主模型实测稳定优先。"""
        cfg = json.loads((REPO / "config" / "model.config.json").read_text(encoding="utf-8"))
        primary = next(p for p in cfg["providers"] if p.get("id") == "openrouter")
        self.assertEqual(primary["models"],
                         ["baidu/ernie-5.5-flash-preview:free", "openrouter/free"])
        self.assertGreaterEqual(len(primary["models"]), 2,
                                "单模型配置会让 empty_content 直接导致当天零创作")
        self.assertTrue(primary.get("structuredOutputs"))
        m = OpenRouterModel(config=primary)
        payload = m.payload([], schema={"type": "object", "properties": {}})
        self.assertEqual(payload["model"], "baidu/ernie-5.5-flash-preview:free")
        self.assertEqual(payload["response_format"]["type"], "json_schema")
        self.assertEqual(payload["provider"], {"require_parameters": True})


class CoolingPrecheckTests(unittest.TestCase):
    """AK1：冷却缩短为 5min；预检跳过只进 meta.skippedCooling，不污染 attempts。"""

    def test_default_cooldown_is_five_minutes(self):
        self.assertEqual(COOLDOWN_SEC, 300, "冷却应由 15min 缩短为 5min")
        cfg = json.loads((REPO / "config" / "model.config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["cooldownSec"], 300, "A 类配置需与代码默认值一致")

    def test_cooling_precheck_does_not_pollute_attempts(self):
        calls = []
        clock = lambda: datetime(2026, 12, 4, tzinfo=TZ8)
        with _TmpRoot() as root:
            cfg = _cfg(_provider("p1", env="TEST_API_KEYS"))
            first = generate([], cfg, env={"TEST_API_KEYS": "bad,good"}, root=root,
                             clock=clock,
                             extra_models={"p1": _factory(calls, fail_keys={"bad"})})
            self.assertTrue(first["ok"])
            calls.clear()
            second = generate([], cfg, env={"TEST_API_KEYS": "bad,good"}, root=root,
                              clock=clock, extra_models={"p1": _factory(calls)})
            self.assertTrue(second["ok"])
            self.assertEqual([k for _, k in calls], ["good"], "冷却中的 key 不得被调用")
            # 预检记录只进 meta，不进 attempts（历史 cooling 占 53% 曾让成功率失真）。
            skipped = second["meta"]["skippedCooling"]
            self.assertEqual([s["keyFingerprint"] for s in skipped], [fingerprint("bad")])
            self.assertFalse(any(a.get("code") == "cooling" for a in second["meta"]["attempts"]))
            state = load_state(root / "data" / "model_state.json")
            self.assertFalse(any(a.get("code") == "cooling" for a in state.get("attempts") or []))

    def test_all_keys_cooling_reports_skipped_without_attempts(self):
        calls = []
        clock = lambda: datetime(2026, 12, 4, tzinfo=TZ8)
        with _TmpRoot() as root:
            cfg = _cfg(_provider("p1", env="TEST_API_KEYS"))
            generate([], cfg, env={"TEST_API_KEYS": "bad"}, root=root, clock=clock,
                     extra_models={"p1": _factory(calls, fail_keys={"bad"})})
            calls.clear()
            out = generate([], cfg, env={"TEST_API_KEYS": "bad"}, root=root, clock=clock,
                           extra_models={"p1": _factory(calls)})
            self.assertFalse(out["ok"])
            self.assertEqual(out["error"], "model_unavailable")
            self.assertEqual(calls, [], "冷却中的 key 不得被调用")
            self.assertEqual(len(out["meta"]["skippedCooling"]), 1)


if __name__ == "__main__":
    unittest.main()
