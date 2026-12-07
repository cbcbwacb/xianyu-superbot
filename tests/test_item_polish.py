import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from item_polish_module import ItemPolishModule


class Response:
    headers = {}

    def __init__(self, payload):
        self.payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def json(self):
        return self.payload


class Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return Response(self.responses.pop(0))


class ItemPolishTests(unittest.IsolatedAsyncioTestCase):
    def make_module(self, responses=()):
        return ItemPolishModule(SimpleNamespace(
            cookie_id='test', cookies_str='_m_h5_tk=test_1',
            session=Session(responses), _safe_str=str,
        ))

    async def test_real_already_polished_response_skips_missing_backup_api(self):
        module = self.make_module([{
            'api': 'mtop.taobao.idle.item.polish', 'data': {},
            'ret': ['FAIL_BIZ_IDLEITEM_POLISH_AGAIN::宝贝已经擦亮过了，请刷新一下~'],
        }])
        with patch('item_polish_module.request_cookie_context', return_value=('_m_h5_tk=test_1', None)):
            result = await module.polish_item('123')
        self.assertTrue(result['success'])
        self.assertTrue(result['skipped'])
        self.assertEqual(len(module.runtime.session.calls), 1)

    async def test_business_failure_preserves_original_reason(self):
        error = 'FAIL_BIZ_DENIED::当前无法擦亮'
        module = self.make_module([{'ret': [error], 'data': {}}])
        with patch('item_polish_module.request_cookie_context', return_value=('_m_h5_tk=test_1', None)):
            result = await module.polish_item('123')
        self.assertFalse(result['success'])
        self.assertEqual(result['error'], error)
        self.assertEqual(len(module.runtime.session.calls), 1)

    async def test_successful_polish_remains_newly_polished(self):
        module = self.make_module([{'ret': ['SUCCESS::调用成功'], 'data': {}}])
        with patch('item_polish_module.request_cookie_context', return_value=('_m_h5_tk=test_1', None)):
            result = await module.polish_item('123')
        self.assertTrue(result['success'])
        self.assertFalse(result.get('skipped', False))

    async def run_batch(self, results):
        module = self.make_module()
        module.runtime.get_all_items = AsyncMock(return_value={
            'success': True, 'items': [{'id': str(i)} for i in range(len(results))],
        })
        module.polish_item = AsyncMock(side_effect=results)
        with patch('item_polish_module.asyncio.sleep', new=AsyncMock()):
            return await module.polish_all_items()

    async def test_repeat_batch_counts_already_polished_separately(self):
        result = await self.run_batch([{'success': True, 'skipped': True}] * 6)
        self.assertTrue(result['success'])
        self.assertEqual((result['total'], result['polished'], result['skipped'], result['failed']), (6, 0, 6, 0))
        self.assertIn('已擦亮 6', result['message'])

    async def test_all_failures_are_not_reported_as_success(self):
        result = await self.run_batch([{'success': False, 'error': '需要验证'}] * 2)
        self.assertFalse(result['success'])
        self.assertEqual(result['failed'], 2)
        self.assertIn('需要验证', result['message'])

    async def test_partial_batch_keeps_every_outcome(self):
        result = await self.run_batch([
            {'success': True}, {'success': True, 'skipped': True},
            {'success': False, 'error': '失败原因'},
        ])
        self.assertTrue(result['success'])
        self.assertEqual((result['total'], result['polished'], result['skipped'], result['failed']), (3, 1, 1, 1))
        self.assertIn('失败原因', result['message'])

    async def test_missing_item_id_is_counted_as_failure(self):
        module = self.make_module()
        module.runtime.get_all_items = AsyncMock(return_value={'success': True, 'items': [{}]})
        module.polish_item = AsyncMock()
        result = await module.polish_all_items()
        self.assertFalse(result['success'])
        self.assertEqual(result['failed'], 1)
        module.polish_item.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
