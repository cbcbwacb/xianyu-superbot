import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from utils.interactive_login import account_lock, run_login


class InteractiveLoginTest(unittest.TestCase):
    def make_owner(self, root):
        return SimpleNamespace(
            pure_user_id='123', project_root=root, executable_path='/test/chrome',
            browser_channel=None, proxy_config={},
            _flatten_cookies_by_domain_preference=lambda records, domains: {'unb': '123'},
            _notify_verification_required=MagicMock(),
        )

    def test_verification_wait_keeps_one_page_then_returns_token_and_closes(self):
        with tempfile.TemporaryDirectory() as root:
            owner = self.make_owner(root)
            page, context, runtime = MagicMock(), MagicMock(), MagicMock()
            page.is_closed.return_value = False
            context.pages = [page]
            runtime.chromium.launch_persistent_context.return_value = context
            count = 0

            def wait(_ms):
                nonlocal count
                count += 1
                if count == 100:
                    owner.last_browser_token_payload = {'accessToken': 'test-token'}

            page.wait_for_timeout.side_effect = wait
            with patch('utils.interactive_login.sync_playwright') as factory, \
                 patch('utils.interactive_login.inspect_page', return_value='slider_verify'):
                factory.return_value.__enter__.return_value = runtime
                self.assertEqual(run_login(owner, 'user', 'secret'), {'unb': '123'})
            context.new_page.assert_not_called()
            page.goto.assert_called_once()
            page.reload.assert_not_called()
            owner._notify_verification_required.assert_called_once()
            context.close.assert_called_once()
            self.assertFalse(account_lock('123').locked())

    def test_cancel_does_not_return_cookies(self):
        with tempfile.TemporaryDirectory() as root:
            owner = self.make_owner(root)
            page, context, runtime = MagicMock(), MagicMock(), MagicMock()
            page.is_closed.return_value = False
            context.pages = [page]
            runtime.chromium.launch_persistent_context.return_value = context
            page.wait_for_timeout.side_effect = lambda _: owner.login_cancel_event.set()
            with patch('utils.interactive_login.sync_playwright') as factory, \
                 patch('utils.interactive_login.inspect_page', return_value='face_verify'):
                factory.return_value.__enter__.return_value = runtime
                self.assertIsNone(run_login(owner, 'user', 'secret'))
            self.assertEqual(owner.last_login_error, '登录已取消')
            context.close.assert_called_once()
            self.assertFalse(account_lock('123').locked())

    def test_duplicate_does_not_start_browser(self):
        with tempfile.TemporaryDirectory() as root:
            owner = self.make_owner(root)
            lock = account_lock('123')
            with lock, patch('utils.interactive_login.sync_playwright') as factory:
                self.assertIsNone(run_login(owner, 'user', 'secret'))
                factory.assert_not_called()


if __name__ == '__main__':
    unittest.main()
