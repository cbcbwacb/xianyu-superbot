import unittest
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
import httpx
from fastapi import FastAPI, Header, HTTPException
from tests.test_unified_auth import FakeDB, snapshot
from utils.auth_state import SessionStore
from utils.browser_cookie_sync import parse_cookies, SyncKeys, register_sync_routes, validate_candidate


class CookieSyncTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = FakeDB()
        SessionStore(self.db).commit('account', 1, snapshot(), '123', 0)
        self.keys = SyncKeys(self.db)
        self.key = self.keys.issue(1, 'account')
        self.manager = SimpleNamespace(live_instances={}, cookie_status={'account': True})
        self.service = SimpleNamespace(db=self.db, start=AsyncMock(return_value={'success':True}), get=Mock(return_value={'account_id':'other'}), manager_getter=lambda: self.manager, active={})
        self.patch = patch('utils.auth_service.get_service', return_value=self.service)
        self.patch.start()
        app = FastAPI()
        def user(authorization: str = Header(default='')):
            if authorization != 'Bearer admin': raise HTTPException(401)
            return {'user_id':1}
        register_sync_routes(app, user)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=('127.0.0.1',1234)),base_url='http://127.0.0.1')
        self.records = [dict(name='unb',value='123',domain='.goofish.com',path='/',secure=True,httpOnly=True)]

    async def asyncTearDown(self):
        await self.client.aclose()
        self.patch.stop()
        self.db.conn.close()

    async def test_cookie_scope_and_full_attributes(self):
        parsed = parse_cookies(self.records)
        self.assertEqual(parsed.values()['unb'],'123')
        self.assertTrue(next(iter(parsed.records.values()))['httpOnly'])
        for domain in ['evil.com','goofish.com.evil.com']:
            with self.assertRaises(ValueError): parse_cookies([dict(self.records[0],domain=domain)])
        with self.assertRaises(ValueError): parse_cookies([dict(self.records[0],value='123\r\ninjected')])

    async def test_keys_rotate_expire_and_bind_owner(self):
        with self.assertRaises(HTTPException): self.keys.issue(2,'account')
        new=self.keys.issue(1,'account')
        with self.assertRaises(HTTPException): self.keys.resolve(self.key)
        self.assertEqual(self.keys.resolve(new),('account',1))
        self.db.conn.execute('UPDATE browser_sync_keys SET expires=?',(time.time()-1,))
        with self.assertRaises(HTTPException): self.keys.resolve(new)

    async def test_rotating_pair_key_preserves_auto_recovery_preference(self):
        self.db.conn.execute(
            'UPDATE browser_sync_keys SET auto_recover=1 WHERE account_id=?',
            ('account',),
        )
        self.db.conn.commit()

        self.keys.issue(1, 'account')

        value = self.db.conn.execute(
            'SELECT auto_recover FROM browser_sync_keys WHERE account_id=?',
            ('account',),
        ).fetchone()[0]
        self.assertEqual(value, 1)

    async def test_auth_required_and_pair_key_has_no_admin_permission(self):
        r=await self.client.post('/auth/browser-sync/push',json={})
        self.assertEqual(r.status_code,401)
        r=await self.client.post('/auth/browser-sync/pair',headers={'Authorization':'Bearer '+self.key},json={'account_id':'account'})
        self.assertEqual(r.status_code,401)

    async def test_push_uses_key_account_not_caller_selected_account(self):
        r=await self.client.post('/auth/browser-sync/push',headers={'Authorization':'Bearer '+self.key},json={'cookies':self.records,'user_agent':'fixture','account_id':'other'})
        self.assertEqual(r.status_code,200)
        self.assertEqual(self.service.start.call_args.args,(1,'extension','account'))
        r=await self.client.get('/auth/browser-sync/status/task',headers={'Authorization':'Bearer '+self.key})
        self.assertEqual(r.status_code,403)

    async def test_revoke_disables_key(self):
        r=await self.client.post('/auth/browser-sync/revoke',headers={'Authorization':'Bearer admin'},json={'account_id':'account'})
        self.assertEqual(r.status_code,200)
        with self.assertRaises(HTTPException):self.keys.resolve(self.key)

    async def test_health_is_scoped_and_detects_expiry_without_leaking_cookies(self):
        self.assertEqual((await self.client.get('/auth/browser-sync/health')).status_code, 401)
        headers = {'Authorization': 'Bearer ' + self.key}
        live = SimpleNamespace(last_token_refresh_status='success', last_session_keepalive_status='success',
                               auth_registration_confirmed=True, ws=SimpleNamespace(closed=False))
        self.manager.live_instances['account'] = live
        r = (await self.client.get('/auth/browser-sync/health', headers=headers)).json()
        self.assertTrue(r['online']); self.assertFalse(r['needs_recovery'])
        self.assertEqual(set(r), {'account_id', 'enabled', 'online', 'needs_recovery', 'authenticating'})
        live.last_session_keepalive_status = 'verification_pending_manual'
        r = (await self.client.get('/auth/browser-sync/health', headers=headers)).json()
        self.assertTrue(r['needs_recovery']); self.assertFalse(r['online'])
        self.manager.cookie_status['account'] = False
        r = (await self.client.get('/auth/browser-sync/health', headers=headers)).json()
        self.assertFalse(r['needs_recovery']); self.assertFalse(r['enabled'])

    async def test_missing_session_can_be_cleared_by_extension(self):
        self.service.get.return_value = {'status': 'not_found', 'message': '会话不存在或无权访问'}
        r = await self.client.get('/auth/browser-sync/status/missing', headers={'Authorization': 'Bearer '+self.key})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['status'], 'not_found')

    async def test_invalid_cookie_never_reaches_service(self):
        r=await self.client.post('/auth/browser-sync/push',headers={'Authorization':'Bearer '+self.key},json={'cookies':[dict(self.records[0],domain='evil.com')],'user_agent':'fixture'})
        self.assertEqual(r.status_code,400)
        self.service.start.assert_not_awaited()

    async def test_remote_clients_rejected(self):
        app=FastAPI();register_sync_routes(app,lambda:{'user_id':1})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app,client=('192.0.2.1',1)),base_url='http://server') as c:
            r=await c.post('/auth/browser-sync/push',headers={'Authorization':'Bearer '+self.key},json={})
            self.assertEqual(r.status_code,403)

    async def test_candidate_validation_never_launches_browser(self):
        class Response:
            status=200
            headers={}
            async def __aenter__(self): return self
            async def __aexit__(self,*_): pass
            async def json(self,**_):return {'ret':['SUCCESS::调用成功'],'data':{'accessToken':'fixture'}}
        session=Mock()
        session.post.return_value=Response()
        cm=AsyncMock();cm.__aenter__.return_value=session
        job=SimpleNamespace(cancel=SimpleNamespace(is_set=lambda:False),set_state=Mock())
        with patch('utils.browser_cookie_sync.aiohttp.ClientSession',return_value=cm):
            result=await validate_candidate(job,snapshot(),{'user_agent':'fixture'}, {})
        self.assertEqual(result['token'],'fixture')
        self.assertEqual(session.post.call_count,1)
        self.assertEqual(result['browser_identity']['source'],'browser_extension')

    async def test_validation_failure_explains_actual_category_without_response_secrets(self):
        for code, category, phrase, calls in [
            ('FAIL_SYS_USER_VALIDATE', 'verification_required', '要求安全验证', 1),
            ('FAIL_SYS_SESSION_EXPIRED', 'session_expired', '登录会话已过期', 1),
            ('FAIL_SYS_TOKEN_EXOIRED', 'token_expired', '签名凭证', 2),
            ('UNEXPECTED', 'unknown', '无法确认失败原因', 1),
            ('SUCCESS', 'success', '未取得匹配账号的消息登录凭证', 1),
        ]:
            with self.subTest(category=category):
                class Response:
                    status = 200
                    headers = {}
                    async def __aenter__(self): return self
                    async def __aexit__(self, *_): pass
                    async def json(self, **_):
                        return {'ret': [code + '::private-response'], 'data': {'url': 'https://example.invalid/private'}}
                session = Mock()
                session.post.return_value = Response()
                cm = AsyncMock(); cm.__aenter__.return_value = session
                job = SimpleNamespace(cancel=SimpleNamespace(is_set=lambda: False), set_state=Mock())
                with patch('utils.browser_cookie_sync.aiohttp.ClientSession', return_value=cm):
                    with self.assertRaises(ValueError) as raised:
                        await validate_candidate(job, snapshot(), {'user_agent': 'fixture'}, {})
                message = str(raised.exception)
                self.assertIn(category, message)
                self.assertIn(phrase, message)
                self.assertIn('原会话未覆盖', message)
                self.assertNotIn('private', message)
                self.assertEqual(session.post.call_count, calls)
