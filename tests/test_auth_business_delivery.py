import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from secure_confirm_decrypted import SecureConfirm
from secure_freeshipping_decrypted import SecureFreeshipping
from utils.order_history_sync import OrderHistoryPageFetcher


class ManagedDeliveryCookieTests(unittest.IsolatedAsyncioTestCase):
    async def test_confirm_response_uses_versioned_cookie_handoff(self):
        live = SimpleNamespace(cookie_id='account')
        confirm = SecureConfirm(None, 'unb=123; cookie2=old', 'account', live)
        headers = {'Set-Cookie': 'cookie2=new; Domain=.goofish.com; Path=/'}

        with patch('secure_confirm_decrypted.apply_response_cookie_context', new=AsyncMock(return_value=True)) as apply_mock, \
             patch('secure_confirm_decrypted.request_account_cookie_context', return_value=('unb=123; cookie2=new', 8)):
            changed = await confirm._apply_response_cookie_updates(
                headers,
                response_url='https://h5api.m.goofish.com/h5/confirm/1.0/',
                request_version=7,
            )

        self.assertTrue(changed)
        apply_mock.assert_awaited_once_with(
            live,
            headers,
            'https://h5api.m.goofish.com/h5/confirm/1.0/',
            7,
        )
        self.assertEqual(confirm.cookies['cookie2'], 'new')

    async def test_freeshipping_response_uses_versioned_cookie_handoff(self):
        live = SimpleNamespace(cookie_id='account')
        shipping = SecureFreeshipping(None, 'unb=123; cookie2=old', 'account', live)

        with patch('secure_freeshipping_decrypted.apply_response_cookie_context', new=AsyncMock(return_value=True)) as apply_mock, \
             patch('secure_freeshipping_decrypted.request_account_cookie_context', return_value=('unb=123; cookie2=new', 4)):
            changed = await shipping._apply_response_cookie_updates(
                {},
                response_url='https://h5api.m.goofish.com/h5/shipping/1.0/',
                request_version=3,
            )

        self.assertTrue(changed)
        apply_mock.assert_awaited_once()
        self.assertEqual(shipping.cookies['cookie2'], 'new')

    async def test_order_history_response_uses_versioned_cookie_handoff(self):
        live = SimpleNamespace(cookie_id='account')
        fetcher = OrderHistoryPageFetcher(
            'unb=123; cookie2=old',
            cookie_id_for_log='account',
            main_instance=live,
        )

        with patch('utils.order_history_sync.apply_response_cookie_context', new=AsyncMock(return_value=True)) as apply_mock, \
             patch('utils.order_history_sync.request_account_cookie_context', return_value=('unb=123; cookie2=new', 10)):
            changed = await fetcher._apply_response_cookie_updates(
                {},
                response_url='https://h5api.m.goofish.com/h5/orders/1.0/',
                request_version=9,
            )

        self.assertTrue(changed)
        apply_mock.assert_awaited_once()
        self.assertEqual(fetcher.cookies['cookie2'], 'new')

    async def test_standalone_order_history_uses_versioned_account_handoff(self):
        fetcher = OrderHistoryPageFetcher(
            'unb=123; cookie2=old',
            cookie_id_for_log='account',
            main_instance=None,
        )
        headers = {'Set-Cookie': 'cookie2=new; Domain=.goofish.com; Path=/'}

        with patch(
            'utils.order_history_sync.commit_account_response_cookie_context',
            return_value=True,
        ) as commit_mock, patch(
            'utils.order_history_sync.request_account_cookie_context',
            return_value=('unb=123; cookie2=new', 11),
        ), patch.object(fetcher, '_persist_cookie_update', new=AsyncMock()) as legacy_write:
            changed = await fetcher._apply_response_cookie_updates(
                headers,
                response_url='https://h5api.m.goofish.com/h5/orders/1.0/',
                request_version=10,
            )

        self.assertTrue(changed)
        commit_mock.assert_called_once_with(
            'account',
            headers,
            'https://h5api.m.goofish.com/h5/orders/1.0/',
            10,
        )
        legacy_write.assert_not_awaited()
        self.assertEqual(fetcher.cookies['cookie2'], 'new')

    async def test_standalone_confirm_and_freeshipping_use_account_handoff(self):
        headers = {'Set-Cookie': 'cookie2=new; Domain=.goofish.com; Path=/'}
        for module_name, worker in (
            ('secure_confirm_decrypted', SecureConfirm(None, 'unb=123; cookie2=old', 'account')),
            ('secure_freeshipping_decrypted', SecureFreeshipping(None, 'unb=123; cookie2=old', 'account')),
        ):
            with self.subTest(module=module_name), patch(
                f'{module_name}.commit_account_response_cookie_context',
                return_value=True,
            ) as commit_mock, patch(
                f'{module_name}.request_account_cookie_context',
                return_value=('unb=123; cookie2=new', 6),
            ):
                changed = await worker._apply_response_cookie_updates(
                    headers,
                    response_url='https://h5api.m.goofish.com/h5/delivery/1.0/',
                    request_version=5,
                )
            self.assertTrue(changed)
            commit_mock.assert_called_once()
            self.assertEqual(worker.cookies['cookie2'], 'new')


if __name__ == '__main__':
    unittest.main()
