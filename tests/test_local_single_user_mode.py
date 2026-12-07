import unittest
from unittest import mock

import httpx

import reply_server


class LocalSingleUserModeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.user = {
            'id': 1,
            'username': 'admin',
            'is_admin': True,
        }
        self.user_patch = mock.patch.object(
            reply_server.db_manager,
            'get_user_by_username',
            return_value=self.user,
        )
        self.user_patch.start()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=reply_server.app),
            base_url='http://127.0.0.1',
            follow_redirects=False,
        )

    async def asyncTearDown(self):
        await self.client.aclose()
        self.user_patch.stop()

    async def test_root_and_legacy_pages_redirect_to_admin(self):
        for path in ('/', '/login.html', '/register.html', '/static/login.html', '/static/register.html'):
            response = await self.client.get(path)
            self.assertEqual(response.status_code, 307, path)
            self.assertEqual(response.headers['location'], '/admin', path)

    async def test_verify_returns_local_admin_without_credentials(self):
        response = await self.client.get('/verify')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            'authenticated': True,
            'user_id': 1,
            'username': 'admin',
            'is_admin': True,
        })

    async def test_protected_dependency_uses_local_admin_without_credentials(self):
        response = await self.client.get('/cookies')
        self.assertNotEqual(response.status_code, 401)
        self.assertNotEqual(response.status_code, 403)

    async def test_request_log_identifies_local_passwordless_mode(self):
        with mock.patch.object(reply_server.logger, 'info') as log_info:
            response = await self.client.get('/verify')

        self.assertEqual(response.status_code, 200)
        messages = [str(call.args[0]) for call in log_info.call_args_list if call.args]
        request_messages = [message for message in messages if 'API请求: GET /verify' in message]
        response_messages = [message for message in messages if 'API响应: GET /verify' in message]
        self.assertTrue(request_messages)
        self.assertTrue(response_messages)
        self.assertTrue(all('【本机单用户·免登录】' in message for message in request_messages + response_messages))
        self.assertTrue(all('未登录' not in message for message in request_messages + response_messages))

    async def test_legacy_login_and_captcha_endpoints_are_disabled(self):
        responses = (
            await self.client.post('/login', json={}),
            await self.client.get('/captcha/generate'),
            await self.client.get('/captcha/check-required'),
            await self.client.post('/generate-captcha', json={'session_id': 'test'}),
            await self.client.post('/verify-captcha', json={'session_id': 'test', 'captcha_code': 'ABCD'}),
            await self.client.post('/send-verification-code', json={'email': 'admin@localhost', 'type': 'login'}),
        )
        for response in responses:
            self.assertEqual(response.status_code, 410, response.request.url.path)


if __name__ == '__main__':
    unittest.main()
