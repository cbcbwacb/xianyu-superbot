import asyncio
import unittest
import json
import time
from unittest.mock import MagicMock, PropertyMock, mock_open, patch

from utils.xianyu_slider_stealth import XianyuSliderStealth
from utils.slider_orchestrator import run_slider_async_with_fallback


class ManualSliderFallbackTest(unittest.TestCase):
    def test_async_preflight_defer_does_not_start_fallback_browser(self):
        slider = MagicMock()
        slider.user_id = "account-1"
        slider.last_verification_feedback = {
            "status": "preflight_deferred",
            "message": "等待风控冷却后再验证",
        }
        slider.async_run = MagicMock(return_value=None)

        async def failed_run(*_args, **_kwargs):
            return False, None

        slider.async_run = failed_run
        with patch("asyncio.to_thread") as fallback:
            result = asyncio.run(run_slider_async_with_fallback(slider, "https://example.com/captcha"))

        self.assertFalse(result.success)
        self.assertIn("等待风控冷却", result.message)
        fallback.assert_not_called()

    def test_manual_qr_probe_does_not_retry_detected_slider(self):
        slider = XianyuSliderStealth.__new__(XianyuSliderStealth)
        slider.pure_user_id = "account-1"
        slider.auto_slider_enabled = False
        slider.solve_slider = MagicMock()
        page = MagicMock()
        page.frames = []
        element = MagicMock()
        element.is_visible.return_value = True
        page.query_selector.side_effect = lambda selector: element if selector == '#nc_1_n1z' else None

        self.assertEqual(slider._detect_qr_code_verification(page), (False, None))
        slider.solve_slider.assert_not_called()

    def test_preflight_defers_recent_hard_reject(self):
        slider = XianyuSliderStealth.__new__(XianyuSliderStealth)
        slider.pure_user_id = "account-1"
        slider.risk_trigger_scene = "token_refresh"
        slider.failure_history_file = "failures.json"
        slider.success_history_file = "success.json"
        records = [{
            "timestamp": time.time(),
            "risk_trigger_scene": "token_refresh",
            "verification_feedback": {
                "status": "failure",
                "fail_code": "8s0tm",
                "message": "验证失败，点击框体重试",
            },
        }]
        with patch("utils.xianyu_slider_stealth.os.path.exists", return_value=True), patch(
            "builtins.open", mock_open(read_data=json.dumps(records))
        ):
            allowed, reason = slider._evaluate_slider_preflight_risk()

        self.assertFalse(allowed)
        self.assertIn("硬拒绝", reason)

    def test_preflight_defers_repeated_failures_without_success(self):
        slider = XianyuSliderStealth.__new__(XianyuSliderStealth)
        slider.pure_user_id = "account-1"
        slider.risk_trigger_scene = "token_refresh"
        slider.failure_history_file = "failures.json"
        slider.success_history_file = "success.json"
        failures = [{
            "timestamp": time.time(),
            "risk_trigger_scene": "token_refresh",
            "verification_feedback": {"status": "failure"},
        } for _ in range(6)]
        with patch("utils.xianyu_slider_stealth.os.path.exists", return_value=True), patch(
            "builtins.open", mock_open(read_data=json.dumps(failures))
        ):
            allowed, reason = slider._evaluate_slider_preflight_risk()

        self.assertFalse(allowed)
        self.assertIn("失败6次", reason)

    def test_preflight_defers_when_browser_uses_different_outbound_ip(self):
        slider = XianyuSliderStealth.__new__(XianyuSliderStealth)
        slider.pure_user_id = "account-1"
        slider.expected_outbound_ip = "203.0.113.10"
        response = MagicMock(ok=True)
        response.json.return_value = {"ip": "198.51.100.20"}
        slider.context = MagicMock()
        slider.context.request.get.return_value = response

        allowed, reason = slider._check_browser_outbound_ip_consistency()

        self.assertFalse(allowed)
        self.assertIn("出口 IP 不一致", reason)

    def test_disabled_auto_slider_waits_for_manual_success_and_snapshots_cookies(self):
        slider = XianyuSliderStealth.__new__(XianyuSliderStealth)
        slider.auto_slider_enabled = False
        slider.manual_slider_timeout = 30
        slider.pure_user_id = "account-1"
        slider.page = MagicMock()
        slider.page.is_closed.return_value = False
        slider.context = object()
        slider.find_slider_elements = MagicMock(return_value=(None, "slider-button", None))
        slider.check_verification_success_fast = MagicMock(return_value=True)
        slider._snapshot_context_cookies = MagicMock(return_value={"unb": "account-1"})

        self.assertTrue(slider.solve_slider())
        self.assertEqual(slider._manual_success_cookies, {"unb": "account-1"})
        slider._snapshot_context_cookies.assert_called_once_with(
            slider.context,
            page=slider.page,
            preferred_domain_suffixes=('goofish.com',),
        )

    @patch("utils.xianyu_slider_stealth.time.sleep", return_value=None)
    def test_cookie_reader_preserves_challenge_x5_while_refreshing_goofish_session(self, _sleep):
        slider = XianyuSliderStealth.__new__(XianyuSliderStealth)
        slider.pure_user_id = "account-1"
        slider.context = object()
        slider.page = MagicMock()
        type(slider.page).url = PropertyMock(return_value="https://www.taobao.com/")
        slider.page.title.return_value = "verified"
        slider._manual_success_cookies = {
            "_m_h5_tk": "stale-taobao-token",
            "x5sec": "token-challenge-x5",
            "x5sectag": "token-challenge-tag",
            "x5secdata": "unrelated-homepage-scope",
        }
        normalized = {
            "unb": "account-1",
            "_m_h5_tk": "goofish-token",
            "x5sec": "homepage-x5",
            "x5secdata": "homepage-api-scope",
        }
        slider._snapshot_context_cookies = MagicMock(return_value=normalized)

        self.assertEqual(slider._get_cookies_after_success(), {
            "unb": "account-1",
            "_m_h5_tk": "goofish-token",
            "x5sec": "token-challenge-x5",
            "x5sectag": "token-challenge-tag",
            "x5secdata": "homepage-api-scope",
        })
        self.assertIsNone(slider._manual_success_cookies)
        slider.page.goto.assert_called_once()
        slider._snapshot_context_cookies.assert_called_once_with(
            slider.context,
            page=slider.page,
            preferred_domain_suffixes=('goofish.com',),
        )

    def test_cookie_reader_uses_manual_snapshot_only_when_page_is_unavailable(self):
        slider = XianyuSliderStealth.__new__(XianyuSliderStealth)
        slider.pure_user_id = "account-1"
        slider.page = MagicMock()
        type(slider.page).url = PropertyMock(side_effect=RuntimeError("page closed"))
        slider._manual_success_cookies = {"unb": "account-1"}

        self.assertEqual(slider._get_cookies_after_success(), {"unb": "account-1"})
        self.assertIsNone(slider._manual_success_cookies)

    @patch("utils.xianyu_slider_stealth.time.sleep", return_value=None)
    def test_browser_token_probe_marks_expired_login_session(self, _sleep):
        slider = XianyuSliderStealth.__new__(XianyuSliderStealth)
        slider.pure_user_id = "account-1"
        slider.risk_trigger_scene = "token_refresh"
        slider.last_browser_token_payload = None
        slider.last_browser_token_status = None
        slider.context = MagicMock()
        slider.page = MagicMock()
        type(slider.page).url = PropertyMock(return_value="https://www.taobao.com/")
        slider.page.title.return_value = "verified"
        slider._manual_success_cookies = {"x5sec": "challenge", "x5sectag": "tag"}
        slider._manual_success_cookie_records = []
        slider._snapshot_context_cookies = MagicMock(return_value={"unb": "account-1"})
        slider._build_browser_mtop_probe_requests = MagicMock(return_value=[{
            "name": "login_token_fetch",
            "url": "https://example.com/token",
        }])
        slider._execute_browser_cookie_warmup_probe = MagicMock(return_value={
            "text": json.dumps({"ret": ["FAIL_SYS_SESSION_EXPIRED::Session过期"]}),
        })

        cookies = slider._get_cookies_after_success()

        self.assertEqual(cookies["x5sec"], "challenge")
        self.assertEqual(slider.last_browser_token_status, "session_expired")
        self.assertIsNone(slider.last_browser_token_payload)

    def test_failed_manual_retry_does_not_reuse_previous_cookie_snapshot(self):
        slider = XianyuSliderStealth.__new__(XianyuSliderStealth)
        slider.auto_slider_enabled = False
        slider.manual_slider_timeout = 30
        slider.pure_user_id = "account-1"
        slider.page = MagicMock()
        slider.page.is_closed.return_value = True
        slider.find_slider_elements = MagicMock(return_value=(None, "slider-button", None))
        slider._manual_success_cookies = {"unb": "previous-account"}

        self.assertFalse(slider.solve_slider())
        self.assertIsNone(slider._manual_success_cookies)

    @patch("utils.xianyu_slider_stealth.time.sleep", return_value=None)
    def test_manual_run_without_slider_keeps_qr_detection_and_returns_immediately(self, _sleep):
        slider = XianyuSliderStealth.__new__(XianyuSliderStealth)
        slider.pure_user_id = "account-1"
        slider.headless = False
        slider.auto_slider_enabled = False
        slider.risk_trigger_scene = "token_refresh"
        slider.disable_headless_warmup = True
        slider.context = object()
        slider.page = MagicMock()
        slider.page.title.return_value = "verification"
        slider.page.content.return_value = "captcha verification"
        slider._check_date_validity = MagicMock(return_value=True)
        slider.init_browser = MagicMock()
        slider._warmup_slider_context = MagicMock()
        slider._is_hard_block_page = MagicMock(return_value=False)
        slider._simulate_human_page_behavior = MagicMock()
        slider.find_slider_elements = MagicMock(return_value=(None, None, None))
        slider._select_monitor_page = MagicMock(return_value=slider.page)
        slider._detect_qr_code_verification = MagicMock(return_value=(False, None))
        slider._save_debug_snapshot = MagicMock()
        slider.close_browser = MagicMock()

        self.assertEqual(slider.run("https://example.com/captcha"), (False, None))
        slider._detect_qr_code_verification.assert_called_once_with(slider.page)


if __name__ == "__main__":
    unittest.main()
