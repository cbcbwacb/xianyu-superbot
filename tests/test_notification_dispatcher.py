import json
import unittest
from unittest.mock import patch

from utils.notification_dispatcher import (
    _send_bark_notification,
    resolve_bark_push_target,
    resolve_bark_push_url,
)


class _FakeResponse:
    status = 200

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def text(self):
        return json.dumps({'code': 200, 'message': 'success'})


class _FakeSession:
    def __init__(self, captured):
        self.captured = captured

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def post(self, url, **kwargs):
        self.captured['url'] = url
        self.captured.update(kwargs)
        return _FakeResponse()


class BarkNotificationTests(unittest.IsolatedAsyncioTestCase):
    def test_public_device_url_resolves_to_json_push_endpoint(self):
        self.assertEqual(
            resolve_bark_push_url('https://api.day.app/device-key-from-copied-url'),
            'https://api.day.app/push',
        )
        self.assertEqual(
            resolve_bark_push_url('https://self-host.example/bark'),
            'https://self-host.example/bark/push',
        )
        self.assertEqual(
            resolve_bark_push_target(
                'https://api.day.app/device-key-from-copied-url',
                'separately-configured-key',
            ),
            ('https://api.day.app/push', 'device-key-from-copied-url'),
        )

    async def test_bark_posts_detailed_title_and_body_as_json(self):
        captured = {}
        config = {
            'server_url': 'https://api.day.app/device-key-from-copied-url',
            'device_key': 'configured-device-key',
            'group': 'xianyu',
        }
        with patch(
            'utils.notification_dispatcher.aiohttp.ClientSession',
            return_value=_FakeSession(captured),
        ):
            sent = await _send_bark_notification(
                config,
                '故障链路: 会话保活\n原因: Session 过期',
                title='⚠️ 闲鱼账号链路失效',
                account_id='account',
            )

        self.assertTrue(sent)
        self.assertEqual(captured['url'], 'https://api.day.app/push')
        self.assertEqual(captured['json']['device_key'], 'device-key-from-copied-url')
        self.assertEqual(captured['json']['title'], '⚠️ 闲鱼账号链路失效')
        self.assertIn('会话保活', captured['json']['body'])
        self.assertIn('Session 过期', captured['json']['body'])


if __name__ == '__main__':
    unittest.main()
