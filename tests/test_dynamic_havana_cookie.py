import unittest

from utils.qr_login import QRLoginManager
from utils.xianyu_slider_stealth import XianyuSliderStealth
from XianyuAutoAsync import XianyuLive


class DynamicHavanaCookieTests(unittest.TestCase):
    def test_qr_login_accepts_dynamic_havana_cookie_name(self):
        manager = QRLoginManager.__new__(QRLoginManager)
        self.assertTrue(manager._has_completed_login_cookies({
            'unb': 'identity',
            'havana_lgc2_123456': 'session',
        }))
        self.assertFalse(manager._has_completed_login_cookies({
            'unb': 'identity',
            '_tb_token_': 'not-session-evidence',
        }))

    def test_interactive_login_accepts_dynamic_havana_cookie_name(self):
        slider = XianyuSliderStealth.__new__(XianyuSliderStealth)
        self.assertTrue(slider._has_completed_login_cookies({
            'unb': 'identity',
            'havana_lgc2_123456': 'session',
        }))
        self.assertFalse(slider._has_completed_login_cookies({
            'unb': 'identity',
            '_m_h5_tk': 'signing-only',
            '_m_h5_tk_enc': 'pair-only',
        }))

    def test_dynamic_havana_cookie_is_protected(self):
        self.assertTrue(
            XianyuSliderStealth._is_protected_session_cookie_name('havana_lgc2_987654')
        )

    def test_delivery_snapshot_does_not_require_every_session_cookie(self):
        result = XianyuLive.protected_merge_cookie_dicts({}, {
            'unb': 'identity',
            'havana_lgc2_123456': 'session',
            '_m_h5_tk': 'token',
            '_m_h5_tk_enc': 'pair',
        })
        self.assertEqual(result['missing_required_fields'], [])


if __name__ == '__main__':
    unittest.main()
