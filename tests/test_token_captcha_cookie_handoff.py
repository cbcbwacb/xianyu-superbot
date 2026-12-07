import asyncio
import os
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from XianyuAutoAsync import ConnectionState, XianyuLive


class TokenCaptchaCookieHandoffTest(unittest.TestCase):
    def setUp(self):
        # These tests exercise the explicit legacy rollback path.
        mode = patch.dict(os.environ, {'XY_UNIFIED_AUTH': 'false'})
        mode.start()
        self.addCleanup(mode.stop)

    def test_challenge_response_cookies_are_passed_to_slider_browser(self):
        instance = XianyuLive.__new__(XianyuLive)
        instance.cookie_id = "account-1"
        instance.cookies_str = "session=old"
        instance.proxy_config = None
        instance.connection_state = ConnectionState.CONNECTED
        instance.ws = MagicMock(closed=False)
        instance.device_id = "device-1"
        instance.is_manual_refresh_active = MagicMock(return_value=False)
        instance._probe_token_request_outbound_ip = AsyncMock(return_value=None)

        slider = MagicMock()
        result = MagicMock(success=False, cookies=None, engine="playwright", message="failed")

        with patch("db_manager.db_manager.get_cookie_details", return_value={"show_browser": False}), patch(
            "utils.xianyu_slider_stealth.XianyuSliderStealth", return_value=slider
        ) as slider_class, patch(
            "utils.slider_orchestrator.run_slider_async_with_fallback",
            AsyncMock(return_value=result),
        ):
            value = asyncio.run(instance._handle_captcha_verification(
                {"data": {"url": "https://example.com/captcha"}},
                initial_cookies_str="session=old; challenge=temporary",
            ))

        self.assertIsNone(value)
        self.assertEqual(
            slider_class.call_args.kwargs["initial_cookies"],
            "session=old; challenge=temporary",
        )

    def test_background_refresh_never_opens_visible_slider_browser(self):
        instance = XianyuLive.__new__(XianyuLive)
        instance.cookie_id = "account-1"
        instance.cookies_str = "session=old"
        instance.proxy_config = None
        instance.connection_state = ConnectionState.CONNECTING
        instance.ws = None
        instance.is_manual_refresh_active = MagicMock(return_value=False)
        instance._pause_account_for_manual_verification = AsyncMock(return_value=True)
        instance._request_stop_after_account_pause = AsyncMock()

        with patch("db_manager.db_manager.get_cookie_details", return_value={"show_browser": True}), patch(
            "utils.xianyu_slider_stealth.XianyuSliderStealth"
        ) as slider_class, patch(
            "utils.slider_orchestrator.run_slider_async_with_fallback",
            AsyncMock(),
        ) as orchestrator:
            value = asyncio.run(instance._handle_captcha_verification(
                {"data": {"url": "https://example.com/captcha"}},
                initial_cookies_str="session=old; challenge=temporary",
            ))

        self.assertIsNone(value)
        instance._pause_account_for_manual_verification.assert_awaited_once()
        instance._request_stop_after_account_pause.assert_awaited_once()
        slider_class.assert_not_called()
        orchestrator.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
