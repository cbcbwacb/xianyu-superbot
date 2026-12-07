import unittest
from unittest.mock import MagicMock

from utils.xianyu_slider_stealth import XianyuSliderStealth


class LoginObservationTest(unittest.TestCase):
    def test_repeated_pending_login_checks_never_open_or_navigate_pages(self):
        slider = XianyuSliderStealth.__new__(XianyuSliderStealth)
        slider.pure_user_id = 'test'
        context, page = MagicMock(), MagicMock()
        slider._select_monitor_page = MagicMock(return_value=page)
        slider._get_context_pages = MagicMock(return_value=[page])
        slider._snapshot_context_cookies = MagicMock(return_value={'cookie2': 'test'})
        slider._detect_pending_identity_verification_cookie_state = MagicMock(return_value=[])
        slider._safe_page_url = MagicMock(return_value='https://www.goofish.com/im')
        slider._page_has_slider = MagicMock(return_value=False)
        slider._page_looks_like_verification = MagicMock(return_value=True)
        slider._check_login_success_by_element = MagicMock(return_value=False)
        slider._has_completed_login_cookies = MagicMock(return_value=True)
        slider._is_logged_in_url = MagicMock(return_value=True)

        for _ in range(100):
            self.assertFalse(slider._probe_context_login_success(context, page)[0])
        context.new_page.assert_not_called()
        page.goto.assert_not_called()
        page.close.assert_not_called()

        slider._page_looks_like_verification.return_value = False
        slider._check_login_success_by_element.return_value = True
        success, returned_page, _ = slider._probe_context_login_success(context, page)
        self.assertTrue(success)
        self.assertIs(returned_page, page)
        context.new_page.assert_not_called()

    def test_reading_face_link_never_clicks_or_evaluates_scripts(self):
        slider = XianyuSliderStealth.__new__(XianyuSliderStealth)
        frame, link = MagicMock(), MagicMock()
        frame.url = 'https://example.com/current-verification'
        frame.query_selector_all.return_value = [link]
        link.inner_text.return_value = '其他验证方式'
        link.get_attribute.return_value = 'https://example.com/other'
        for _ in range(100):
            self.assertEqual(slider._get_face_verification_url(frame), frame.url)
        link.click.assert_not_called()
        frame.evaluate.assert_not_called()


if __name__ == '__main__':
    unittest.main()
