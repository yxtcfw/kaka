"""fetch guard 注入式单测：虚拟时钟 + 注入 fetch_fn，零真实网络、零真实 sleep。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from collectors.guard import (  # noqa: E402
    GuardDenied, GuardError, GuardTimeout, create_fetch_guard,
    normalize_response, parse_robots, robots_allowed,
)

URL = "https://suggestion.baidu.com/su?wd=x"


def base_policy(**overrides):
    """测试基线：关闭 robots 干扰、固定 jitter，使等待可精确断言。"""
    policy = {
        "enabled": True,
        "respectRobots": False,
        "crawlDelayFallbackMs": 0,
        "rpm": 60,
        "minIntervalMs": 0,
        "jitterMs": 0,
        "maxRetries": 0,
        "backoffBaseMs": 1000,
        "backoffMaxMs": 10000,
        "retryStatuses": [429, 500, 502, 503, 504],
    }
    policy.update(overrides)
    return policy


def ok_fetch(url=None, *, headers=None, timeout=None, method=None):
    return "cb({s:['词']});"


class SafetyValveTests(unittest.TestCase):
    def test_default_refuses_network(self):
        guard = create_fetch_guard(base_policy())
        with self.assertRaises(GuardError) as ctx:
            guard.request(URL)
        self.assertEqual(ctx.exception.reason, "no-fetchFn")

    def test_disabled_hard_denies(self):
        guard = create_fetch_guard(
            base_policy(enabled=False), {"fetch_fn": ok_fetch}
        )
        with self.assertRaises(GuardDenied) as ctx:
            guard.request(URL)
        self.assertEqual(ctx.exception.reason, "disabled")

    def test_throttle_only_needs_no_fetch(self):
        guard = create_fetch_guard(base_policy(minIntervalMs=0), {})
        guard.throttle_only()
        self.assertEqual(guard.get_stats()["externalCalls"], 1)


class RequestTests(unittest.TestCase):
    def test_user_agent_injected_every_request(self):
        seen = []

        def fetch(url, *, headers=None, timeout=None, method=None):
            seen.append(dict(headers or {}))
            return "ok"

        guard = create_fetch_guard(
            base_policy(userAgent="test-bot/1.0"), {"fetch_fn": fetch}
        )
        guard.request(URL)
        guard.request(URL)
        self.assertEqual(len(seen), 2)
        self.assertTrue(all(h.get("User-Agent") == "test-bot/1.0" for h in seen))

    def test_response_normalization_str_and_dict(self):
        self.assertEqual(normalize_response("raw")["status"], 200)
        shaped = normalize_response({"status": 429, "text": "slow", "headers": {"Retry-After": "1"}})
        self.assertEqual(shaped["status"], 429)
        self.assertEqual(shaped["text"], "slow")

    def test_robots_skipped_when_disabled(self):
        guard = create_fetch_guard(base_policy(), {"fetch_fn": ok_fetch})
        result = guard.request(URL)
        self.assertFalse(result["robots"]["checked"])
        self.assertEqual(guard.get_stats()["robotsChecked"], 0)


class ThrottleTests(unittest.TestCase):
    def test_rpm_window_waits_on_virtual_clock(self):
        guard = create_fetch_guard(
            base_policy(rpm=2, minIntervalMs=0),
            {"fetch_fn": ok_fetch, "random_fn": lambda: 0.0},
        )
        guard.request(URL)
        guard.request(URL)
        guard.request(URL)
        stats = guard.get_stats()
        self.assertEqual(stats["requests"], 3)
        self.assertGreater(stats["waitsMs"], 0)

    def test_min_interval_enforced(self):
        guard = create_fetch_guard(
            base_policy(minIntervalMs=500),
            {"fetch_fn": ok_fetch, "random_fn": lambda: 0.0},
        )
        guard.request(URL)
        guard.request(URL)
        self.assertEqual(guard.get_stats()["waitsMs"], 500)

    def test_jitter_adds_once_and_not_reaccumulated(self):
        guard = create_fetch_guard(
            base_policy(minIntervalMs=0, jitterMs=100),
            {"fetch_fn": ok_fetch, "random_fn": lambda: 0.5},
        )
        guard.request(URL)  # 首次无 last_at，不加 jitter
        guard.request(URL)  # 第二次：floor(0.5*100)=50
        guard.request(URL)  # 第三次：应仍为 50，不累积成 100
        self.assertEqual(guard.get_stats()["waitsMs"], 100)


class BackoffTests(unittest.TestCase):
    def test_retry_after_numeric_seconds_priority(self):
        responses = [
            {"status": 429, "text": "slow", "headers": {"Retry-After": "2"}},
            "ok",
        ]
        calls = {"n": 0}

        def fetch(url, *, headers=None, timeout=None, method=None):
            value = responses[min(calls["n"], len(responses) - 1)]
            calls["n"] += 1
            return value

        guard = create_fetch_guard(
            base_policy(maxRetries=1),
            {"fetch_fn": fetch, "random_fn": lambda: 0.0},
        )
        result = guard.request(URL)
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(guard.get_stats()["waitsMs"], 2000)
        self.assertEqual(guard.get_stats()["retries"], 1)

    def test_retry_after_http_date(self):
        from email.utils import formatdate

        responses = [
            {"status": 503, "text": "busy", "headers": {"Retry-After": formatdate(usegmt=True)}},
            "ok",
        ]
        calls = {"n": 0}

        def fetch(url, *, headers=None, timeout=None, method=None):
            value = responses[min(calls["n"], len(responses) - 1)]
            calls["n"] += 1
            return value

        guard = create_fetch_guard(
            base_policy(maxRetries=1),
            {"fetch_fn": fetch, "random_fn": lambda: 0.0},
        )
        guard.request(URL)
        # HTTP 日期解析成功（非抛错），等待由 Retry-After 决定
        self.assertEqual(guard.get_stats()["retries"], 1)

    def test_5xx_exponential_capped(self):
        def always_500(url, *, headers=None, timeout=None, method=None):
            return {"status": 500, "text": "err", "headers": {}}

        guard = create_fetch_guard(
            base_policy(maxRetries=2, backoffBaseMs=1000, backoffMaxMs=1500),
            {"fetch_fn": always_500, "random_fn": lambda: 0.0},
        )
        with self.assertRaises(GuardError):
            guard.request(URL)
        stats = guard.get_stats()
        self.assertEqual(stats["retries"], 2)
        self.assertEqual(stats["waitsMs"], 2500)  # 1000 + min(2000,1500)

    def test_exhausted_raises(self):
        def always_429(url, *, headers=None, timeout=None, method=None):
            return {"status": 429, "text": "slow", "headers": {}}

        guard = create_fetch_guard(
            base_policy(maxRetries=1),
            {"fetch_fn": always_429, "random_fn": lambda: 0.0},
        )
        with self.assertRaises(GuardError):
            guard.request(URL)

    def test_timeout_classified(self):
        def timeout_fetch(url, *, headers=None, timeout=None, method=None):
            raise TimeoutError("timed out")

        guard = create_fetch_guard(
            base_policy(maxRetries=0), {"fetch_fn": timeout_fetch}
        )
        with self.assertRaises(GuardTimeout):
            guard.request(URL)
        self.assertEqual(guard.get_stats()["timeouts"], 1)


class RobotsTests(unittest.TestCase):
    def test_longest_prefix_and_allow_priority(self):
        text = "User-agent: *\nDisallow: /private\nAllow: /private/public\n"
        self.assertFalse(robots_allowed(text, "https://x.com/private/x", "bot")["allowed"])
        self.assertTrue(robots_allowed(text, "https://x.com/private/public", "bot")["allowed"])

    def test_specific_ua_group_wins(self):
        text = (
            "User-agent: *\nDisallow: /\n\n"
            "User-agent: autoskill-collector\nDisallow: /private\n"
        )
        groups = parse_robots(text)["groups"]
        verdict = robots_allowed(text, "https://x.com/public", "autoskill-collector")
        self.assertEqual(len(groups), 2)
        self.assertTrue(verdict["allowed"])

    def test_disallow_denies_without_fetch(self):
        calls = {"n": 0}

        def fetch(url, *, headers=None, timeout=None, method=None):
            calls["n"] += 1
            return "ok"

        guard = create_fetch_guard(
            base_policy(respectRobots=True),
            {"fetch_fn": fetch, "robots_txt": "User-agent: *\nDisallow: /"},
        )
        with self.assertRaises(GuardDenied) as ctx:
            guard.request(URL)
        self.assertEqual(ctx.exception.reason, "robots")
        self.assertEqual(calls["n"], 0)
        self.assertEqual(guard.get_stats()["denied"], 1)

    def test_fallback_crawl_delay(self):
        guard = create_fetch_guard(
            base_policy(respectRobots=False, crawlDelayFallbackMs=500),
            {"fetch_fn": ok_fetch, "random_fn": lambda: 0.0},
        )
        result = guard.request(URL)
        self.assertEqual(result["robots"]["crawlDelayMs"], 500)
        self.assertEqual(guard.get_stats()["waitsMs"], 500)

    def test_raw_request_skips_robots(self):
        guard = create_fetch_guard(
            base_policy(respectRobots=True),
            {"fetch_fn": ok_fetch, "robots_txt": "User-agent: *\nDisallow: /"},
        )
        result = guard.raw_request(URL)
        self.assertTrue(result["ok"])
        self.assertFalse(result["robots"]["checked"])


class StatsTests(unittest.TestCase):
    def test_stats_complete_and_reset(self):
        guard = create_fetch_guard(base_policy(), {"fetch_fn": ok_fetch})
        guard.request(URL)
        stats = guard.get_stats()
        expected = {
            "requests", "retries", "waitsMs", "denied", "timeouts",
            "robotsChecked", "concurrencyPeak", "errors", "externalCalls",
        }
        self.assertTrue(expected <= set(stats))
        guard.reset_stats()
        self.assertEqual(guard.get_stats()["requests"], 0)
        self.assertEqual(guard.get_stats()["concurrencyPeak"], 1)


if __name__ == "__main__":
    unittest.main()
