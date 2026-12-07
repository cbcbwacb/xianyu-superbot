import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from item_polish_module import ItemPolishModule
from utils.item_publisher import ItemPublisher
from utils.order_history_sync import classify_order_history_api_error
from utils.rate_service import RATE_API_URL, RateService
from utils.red_flower_service import RED_FLOWER_API_URL, RedFlowerService


class OptionalServiceCookieHandoffTests(unittest.IsolatedAsyncioTestCase):
    class Response:
        status = 200
        cookies = {}

        def __init__(self, payload, headers=None):
            self.payload = payload
            self.headers = headers or {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def text(self):
            return json.dumps(self.payload, ensure_ascii=False)

    class Session:
        def __init__(self, responses):
            self.responses = list(responses)
            self.calls = []

        def post(self, url, **kwargs):
            self.calls.append((url, kwargs))
            return self.responses.pop(0)

    async def test_item_publisher_commits_response_through_versioned_store(self):
        publisher = ItemPublisher(
            'unb=123; cookie2=old; _m_h5_tk=old_1',
            cookie_id='account',
        )
        response = SimpleNamespace(headers={'Set-Cookie': 'cookie2=rotated; Domain=.goofish.com; Path=/'})
        request_url = 'https://h5api.m.goofish.com/h5/publish/1.0/'

        with patch('utils.item_publisher.commit_account_response_cookie_context', return_value=True), \
             patch('utils.item_publisher.request_account_cookie_context', return_value=(
                 'unb=123; cookie2=rotated; _m_h5_tk=rotated_2',
                 6,
             )):
            changed = publisher._update_cookies_from_response(response, request_url, 5)

        self.assertTrue(changed)
        self.assertEqual(publisher.cookies['cookie2'], 'rotated')

    async def test_item_publisher_retries_token_empty_once_with_rotated_signing_cookie(self):
        publisher = ItemPublisher(
            'unb=123; cookie2=session; _m_h5_tk=old_1; _m_h5_tk_enc=oldpair',
            cookie_id='account',
        )
        publisher.session = self.Session([
            self.Response(
                {'ret': ['FAIL_SYS_TOKEN_EMPTY::令牌为空']},
                {'Set-Cookie': '_m_h5_tk=new_2; Domain=.goofish.com; Path=/'},
            ),
            self.Response({'ret': ['SUCCESS::调用成功'], 'data': {'ok': True}}),
        ])
        old_cookie = 'unb=123; cookie2=session; _m_h5_tk=old_1; _m_h5_tk_enc=oldpair'
        new_cookie = 'unb=123; cookie2=session; _m_h5_tk=new_2; _m_h5_tk_enc=newpair'

        with patch('utils.item_publisher.request_account_cookie_context', side_effect=[
            (old_cookie, 5),
            (new_cookie, 6),
            (new_cookie, 6),
        ]), patch(
            'utils.item_publisher.commit_account_response_cookie_context',
            side_effect=[True, False],
        ):
            result = await publisher._post_mtop(
                api_name='test.publish',
                version='1.0',
                payload={'itemId': '1'},
                spm_cnt='test',
                spm_pre='test',
            )

        self.assertTrue(result['data']['ok'])
        self.assertEqual(len(publisher.session.calls), 2)
        self.assertEqual(publisher.session.calls[0][1]['headers']['cookie'], old_cookie)
        self.assertEqual(publisher.session.calls[1][1]['headers']['cookie'], new_cookie)
        self.assertNotEqual(
            publisher.session.calls[0][1]['params']['sign'],
            publisher.session.calls[1][1]['params']['sign'],
        )

    def test_optional_services_classify_token_empty_for_bounded_retry(self):
        ret = ['FAIL_SYS_TOKEN_EMPTY::令牌为空']
        self.assertTrue(RateService._is_token_expired(ret))
        self.assertTrue(RedFlowerService._is_token_expired(ret))
        self.assertEqual(classify_order_history_api_error(ret).kind, 'session_expired')

    async def test_rate_service_uses_versioned_handoff_without_legacy_save(self):
        service = RateService('unb=123; cookie2=old; _m_h5_tk=old_1', account_id='account')
        managed_old = 'unb=123; cookie2=managed; _m_h5_tk=managed_1'
        managed_new = 'unb=123; cookie2=rotated; _m_h5_tk=rotated_2'
        response = SimpleNamespace(headers={'Set-Cookie': 'cookie2=rotated; Domain=.goofish.com; Path=/'})

        with patch('utils.rate_service.request_account_cookie_context', side_effect=[
            (managed_old, 7),
            (managed_new, 8),
        ]), patch('utils.rate_service.commit_account_response_cookie_context', return_value=True), \
             patch.object(service, '_persist_cookie_if_needed', new=AsyncMock()) as legacy_save:
            version = service._load_managed_cookie_context(RATE_API_URL)
            changed = await service._apply_response_cookie_context(response, RATE_API_URL, version)

        self.assertTrue(changed)
        self.assertEqual(service.cookies_dict['cookie2'], 'rotated')
        legacy_save.assert_not_awaited()

    async def test_red_flower_service_uses_versioned_handoff_without_legacy_save(self):
        service = RedFlowerService('unb=123; cookie2=old; _m_h5_tk=old_1', account_id='account')
        managed_old = 'unb=123; cookie2=managed; _m_h5_tk=managed_1'
        managed_new = 'unb=123; cookie2=rotated; _m_h5_tk=rotated_2'
        response = SimpleNamespace(headers={'Set-Cookie': 'cookie2=rotated; Domain=.goofish.com; Path=/'})

        with patch('utils.red_flower_service.request_account_cookie_context', side_effect=[
            (managed_old, 3),
            (managed_new, 4),
        ]), patch('utils.red_flower_service.commit_account_response_cookie_context', return_value=True), \
             patch.object(service, '_persist_cookie_if_needed', new=AsyncMock()) as legacy_save:
            version = service._load_managed_cookie_context(RED_FLOWER_API_URL)
            changed = await service._apply_response_cookie_context(response, RED_FLOWER_API_URL, version)

        self.assertTrue(changed)
        self.assertEqual(service.cookies_dict['cookie2'], 'rotated')
        legacy_save.assert_not_awaited()

    async def test_item_polish_does_not_directly_overwrite_runtime_cookie(self):
        runtime = SimpleNamespace(
            cookie_id='account',
            cookies={'unb': '123', 'cookie2': 'old'},
            cookies_str='unb=123; cookie2=old',
            update_config_cookies=AsyncMock(),
        )
        module = ItemPolishModule(runtime)
        response = SimpleNamespace(headers={'set-cookie': 'cookie2=rotated; Path=/'})

        with patch('item_polish_module.apply_response_cookie_context', new=AsyncMock(return_value=True)) as apply_mock:
            await module._sync_cookies_from_response(
                response,
                'https://h5api.m.goofish.com/h5/mtop.taobao.idle.item.polish/1.0/',
                5,
            )

        apply_mock.assert_awaited_once()
        runtime.update_config_cookies.assert_not_awaited()
        self.assertEqual(runtime.cookies['cookie2'], 'old')


if __name__ == '__main__':
    unittest.main()
