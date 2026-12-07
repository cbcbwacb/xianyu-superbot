import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi import FastAPI, Header, HTTPException

from utils.auth_routes import register_routes, start_password


class AuthAPITest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.service = SimpleNamespace(start=AsyncMock(return_value={'success': True, 'session_id': 'auth_test'}),
            get=Mock(return_value={'status': 'processing', 'stage': 'connecting'}),
            cancel_job=Mock(return_value={'status': 'cancelled'}),
            db=SimpleNamespace(get_cookie_details=Mock(return_value=None)))
        self.patch = patch('utils.auth_routes.get_service', return_value=self.service)
        self.patch.start()
        app = FastAPI()
        def current_user(authorization: str = Header(default='')):
            if authorization != 'Bearer fixture':
                raise HTTPException(status_code=401)
            return {'user_id': 7}
        register_routes(app, current_user)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test')

    async def asyncTearDown(self):
        await self.client.aclose()
        self.patch.stop()

    async def test_auth_required_before_start(self):
        response = await self.client.post('/auth/login', json={'mode': 'qr'})
        self.assertEqual(response.status_code, 401)
        self.service.start.assert_not_awaited()

    async def test_account_qr_uses_authenticated_owner(self):
        response = await self.client.post('/auth/login', json={'mode': 'qr', 'account_id': 'account', 'user_id': 999}, headers={'Authorization': 'Bearer fixture'})
        self.assertEqual(response.status_code, 200)
        self.service.start.assert_awaited_once_with(7, 'qr', 'account')

    async def test_background_renewal_uses_selected_account_and_authenticated_owner(self):
        response = await self.client.post(
            '/auth/login', json={'mode': 'background_renewal', 'account_id': 'account', 'user_id': 999},
            headers={'Authorization': 'Bearer fixture'},
        )
        self.assertEqual(response.json()['session_id'], 'auth_test')
        self.service.start.assert_awaited_once_with(7, 'background_renewal', 'account')

    async def test_status_and_cancel_scope_to_owner(self):
        headers = {'Authorization': 'Bearer fixture'}
        response = await self.client.get('/auth/sessions/auth_test', headers=headers)
        self.assertEqual(response.json()['stage'], 'connecting')
        self.service.get.assert_called_once_with('auth_test', 7)
        await self.client.post('/auth/sessions/auth_test/cancel', headers=headers)
        self.service.cancel_job.assert_called_once_with('auth_test', 7)

    async def test_saved_password_never_required_in_chat_and_missing_uses_qr(self):
        self.service.db.get_cookie_details.return_value = {'user_id': 7, 'username': '', 'password': ''}
        await start_password({'account_id': 'account', 'refresh_mode': True}, {'user_id': 7})
        self.service.start.assert_awaited_once_with(7, 'qr', 'account')

    async def test_refresh_cannot_read_another_users_credentials(self):
        self.service.db.get_cookie_details.return_value = {'user_id': 8, 'username': 'private', 'password': 'private'}
        result = await start_password({'account_id': 'account', 'refresh_mode': True}, {'user_id': 7})
        self.assertFalse(result['success'])
        self.service.start.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
