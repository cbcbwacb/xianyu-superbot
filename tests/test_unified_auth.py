import asyncio
import json
import sqlite3
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from utils.auth_state import (
    CookieSnapshot,
    SessionStore,
    StaleSession,
    classify,
    cookie_capabilities,
    missing_delivery_cookie_fields,
    safe_result_codes,
    token_from,
)
from utils.auth_service import AuthService
from utils.auth_runtime import wait_registration, incoming_messages
from utils.auth_runtime import refresh, apply_business_cookies
from utils.auth_business import (
    commit_account_cookie_header_context,
    commit_account_response_cookie_context,
    request_account_cookie_context,
)


class FakeDB:
    def __init__(self):
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(':memory:', check_same_thread=False)
        self.conn.execute('''CREATE TABLE cookies (id TEXT PRIMARY KEY,value TEXT,user_id INTEGER,
            username TEXT,password TEXT,qr_login_grace_until INTEGER)''')
        self.conn.commit()
        self._encrypt_secret = lambda text: 'encrypted:' + text
        self._decrypt_secret = lambda text: text.removeprefix('encrypted:')
        self.auth_recovery_calls = []

    def get_cookie_details(self, cid):
        row = self.conn.execute('SELECT value,user_id,username,password FROM cookies WHERE id=?', (cid,)).fetchone()
        if row:
            return dict(value=self._decrypt_secret(row[0]), user_id=row[1], username=row[2], password=row[3])

    def get_all_cookies(self):
        return {r[0]: self._decrypt_secret(r[1]) for r in self.conn.execute('SELECT id,value FROM cookies')}

    def set_cookie_qr_login_grace_until(self, *_):
        pass

    def save_cookie_status(self, *_):
        pass

    def update_cookie_status_note(self, *_):
        pass

    def record_auth_recovery_success(self, *args, **kwargs):
        self.auth_recovery_calls.append((args, kwargs))
        return {
            'failed_log_id': 7,
            'recovery_log_id': 8,
            'failed_result_code': 'session_expired',
            'failed_trigger_scene': 'session_keepalive',
        }


def snapshot(identity='123', value='session'):
    return CookieSnapshot.from_header(f'unb={identity}; cookie2={value}; _m_h5_tk=sign_9999999999999')


class CookieTests(unittest.TestCase):
    def test_domain_path_secure_and_expiration(self):
        cookies = CookieSnapshot([
            dict(name='a', value='root', domain='.goofish.com', path='/'),
            dict(name='a', value='nested', domain='h5api.m.goofish.com', path='/h5', secure=True),
            dict(name='gone', value='expired', domain='.goofish.com', expires=1),
        ])
        self.assertEqual(cookies.header('https://h5api.m.goofish.com/h5/api'), 'a=nested; a=root')
        self.assertEqual(cookies.header('http://h5api.m.goofish.com/h5/api'), 'a=root')
        self.assertEqual(cookies.header('https://h5api.m.goofish.com/h5evil'), 'a=root')
        self.assertEqual(cookies.header('https://evilgoofish.com/'), '')

    def test_explicit_delete_does_not_resurrect_old_cookie(self):
        cookies = snapshot()
        cookies.update_response({'Set-Cookie': ['cookie2=; Domain=.goofish.com; Path=/; Max-Age=0',
                                              'new=one; Path=/; Secure; HttpOnly']}, 'https://www.goofish.com/im')
        self.assertNotIn('cookie2', cookies.values())
        self.assertEqual(cookies.values()['new'], 'one')
        self.assertNotIn('new', cookies.values('https://h5api.m.goofish.com/'))

    def test_reject_cross_domain_set_cookie(self):
        cookies = snapshot()
        cookies.update_response({'Set-Cookie': 'unb=attacker; Domain=evil.com'}, 'https://www.goofish.com/im')
        self.assertEqual(cookies.values()['unb'], '123')

    def test_success_needs_server_ret_and_token(self):
        self.assertIsNone(token_from({'data': {'accessToken': 'not-enough'}}))
        self.assertIsNone(token_from({'ret': ['FAIL_SYS_USER_VALIDATE'], 'data': {'accessToken': 'not-enough'}}))
        self.assertEqual(token_from({'ret': ['SUCCESS::调用成功'], 'data': {'accessToken': 'ok'}}), 'ok')

    def test_error_classification(self):
        for code, state in [('FAIL_SYS_SESSION_EXPIRED', 'session_expired'),
                            ('FAIL_SYS_TOKEN_EMPTY', 'token_expired'),
                            ('FAIL_SYS_TOKEN_EXOIRED', 'token_expired'),
                            ('RGV587_ERROR', 'verification_required'), ('FAIL_SYS_USER_VALIDATE', 'verification_required')]:
            self.assertEqual(classify({'ret': [code]}), state)
        self.assertEqual(classify({'ret': ['unexpected login message']}), 'unknown')

    def test_unknown_result_code_is_sanitized_without_response_message(self):
        payload = {'ret': ['FAIL_WEIRD_CODE::secret account detail']}
        self.assertEqual(safe_result_codes(payload), ['FAIL_WEIRD_CODE'])

    def test_cookie_capabilities_separate_cookie_evidence_from_server_readiness(self):
        capabilities = cookie_capabilities(
            {'unb': '123', 'cookie2': 'session', '_m_h5_tk': 'sign', '_m_h5_tk_enc': 'pair'},
            token_present=True,
            registration_confirmed=True,
        )
        self.assertTrue(capabilities['identity_cookie_ready'])
        self.assertTrue(capabilities['message_chain_ready'])
        self.assertTrue(capabilities['delivery_http_cookie_ready'])
        self.assertTrue(capabilities['h5_signing_pair_ready'])
        self.assertNotIn('123', str(capabilities))

    def test_cookie_capabilities_accept_dynamic_havana_name_and_require_h5_pair(self):
        missing_pair = cookie_capabilities({
            'unb': 'identity',
            'havana_lgc2_123456': 'session',
            '_m_h5_tk': 'token',
        })
        self.assertTrue(missing_pair['session_cookie_evidence'])
        self.assertFalse(missing_pair['delivery_http_cookie_ready'])

        complete = cookie_capabilities({
            'unb': 'identity',
            'havana_lgc2_123456': 'session',
            '_m_h5_tk': 'token',
            '_m_h5_tk_enc': 'encrypted-pair',
        })
        self.assertTrue(complete['delivery_http_cookie_ready'])

    def test_delivery_cookie_requirement_accepts_any_session_evidence(self):
        base = {
            'unb': 'identity',
            '_m_h5_tk': 'token',
            '_m_h5_tk_enc': 'pair',
        }
        for session_name in ('cookie2', 'sgcookie', 't', 'havana_lgc2_123456'):
            with self.subTest(session_name=session_name):
                self.assertEqual(
                    missing_delivery_cookie_fields({**base, session_name: 'session'}),
                    [],
                )

        self.assertEqual(
            missing_delivery_cookie_fields(base),
            ['cookie2|sgcookie|t|havana_lgc2_*'],
        )


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.store = SessionStore(self.db)

    def tearDown(self):
        self.db.conn.close()

    def test_version_rejects_late_response_and_keeps_new_cookie(self):
        self.store.commit('account', 1, snapshot(), '123', 0)
        self.store.commit('account', 1, snapshot(value='new'), '123', 1)
        with self.assertRaises(StaleSession):
            self.store.commit('account', 1, snapshot(value='old'), '123', 1)
        self.assertEqual(self.store.read('account')[1].values()['cookie2'], 'new')
        self.assertIn('cookie2=new', self.db.get_cookie_details('account')['value'])

    def test_ownership_and_identity_checks_are_atomic(self):
        self.store.commit('account', 1, snapshot(), '123', 0)
        with self.assertRaises(PermissionError):
            self.store.commit('account', 2, snapshot(value='bad'), '123', 1)
        with self.assertRaises(ValueError):
            self.store.commit('account', 1, snapshot(), '456', 1)
        self.assertEqual(self.store.read('account')[0], 1)

    def test_new_login_replaces_instead_of_merging_stale_fields(self):
        old = snapshot()
        old.records[('x5sec', '.goofish.com', '/')] = dict(name='x5sec', value='old', domain='.goofish.com', path='/')
        self.store.commit('account', 1, old, '123', 0)
        self.store.commit('account', 1, snapshot(), '123', 1)
        self.assertNotIn('x5sec', self.store.read('account')[1].values())

    def test_lease_prevents_other_process_and_expired_owner_commit(self):
        self.assertTrue(self.store.acquire('account:account', 'first'))
        self.assertFalse(self.store.acquire('account:account', 'second'))
        self.store.release('account:account', 'second')
        self.assertFalse(self.store.acquire('account:account', 'second'))
        self.db.conn.execute('UPDATE auth_leases SET expires=0')
        self.db.conn.commit()
        self.assertTrue(self.store.acquire('account:account', 'second'))
        with self.assertRaises(StaleSession):
            self.store.commit('account', 1, snapshot(), '123', 0, lease_owner='first')
        self.assertEqual(self.store.read('account')[0], 0)

    def test_snapshots_and_passwords_are_encrypted(self):
        self.store.commit('account', 1, snapshot(), '123', 0, username='user', password='secret')
        row = self.db.conn.execute('SELECT records FROM auth_snapshots').fetchone()
        self.assertTrue(row[0].startswith('encrypted:'))
        self.assertEqual(self.db.get_cookie_details('account')['password'], 'encrypted:secret')

    def test_cookie_expiration_keeps_attributes_without_resurrecting_cookie(self):
        candidate = snapshot()
        now = time.time()
        candidate.records[('cookie2', '.goofish.com', '/')]['expires'] = now + 10
        self.store.commit('account', 1, candidate, '123', 0)
        with patch('utils.auth_state.time.time', return_value=now + 20):
            _, loaded, identity, _ = self.store.read('account')
            self.assertIsNotNone(loaded)
            self.assertEqual(identity, '123')
            self.assertNotIn('cookie2', loaded.values())

    def test_platform_identity_cannot_have_two_runtime_accounts(self):
        self.store.commit('account', 1, snapshot(), '123', 0)
        with self.assertRaises(ValueError):
            self.store.commit('duplicate', 1, snapshot(), '123', 0)
        self.assertIsNone(self.db.get_cookie_details('duplicate'))


class RegistrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_matching_server_ack_is_online(self):
        push = json.dumps({'body': {'syncPushPackage': []}})
        unrelated = json.dumps({'code': 200, 'headers': {'mid': 'other'}})
        ack = json.dumps({'code': 200, 'headers': {'mid': 'registration'}})
        ws = SimpleNamespace(recv=AsyncMock(side_effect=[push, unrelated, ack]))
        self.assertEqual(await wait_registration(ws, 'registration'), [push, unrelated])

    async def test_rejected_registration_is_not_online(self):
        ws = SimpleNamespace(recv=AsyncMock(return_value=json.dumps({'code': 401, 'headers': {'mid': 'reg'}})))
        with self.assertRaises(RuntimeError):
            await wait_registration(ws, 'reg')

    async def test_registration_timeout(self):
        async def recv():
            await asyncio.sleep(10)
        with self.assertRaises(TimeoutError):
            await wait_registration(SimpleNamespace(recv=recv), 'reg', timeout=.01)

    async def test_preserves_early_push_order(self):
        class Socket:
            async def __aiter__(self):
                yield 'later'
        self.assertEqual([x async for x in incoming_messages(Socket(), ['early'])], ['early', 'later'])


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = FakeDB()
        self.store = SessionStore(self.db)
        self.store.commit('account', 1, snapshot(), '123', 0)
        self.responses = []
        self.calls = []
        self.urls = []
        class Response:
            status = 200
            def __init__(self, payload, headers, status=200):
                self.payload, self.headers, self.status = payload, headers, status
            async def __aenter__(self):
                return self
            async def __aexit__(self, *_):
                pass
            async def json(self, **_):
                return self.payload
        def post(url, **kwargs):
            self.calls.append(kwargs)
            self.urls.append(url)
            return Response(*self.responses.pop(0))
        self.live = SimpleNamespace(cookie_id='account', user_id=1, cookies_str='unb=123; cookie2=old',
                                    device_id='device', _auth_snapshot_version=1,
                                    session=SimpleNamespace(closed=False, post=post),
                                    _set_runtime_cookie_state=Mock(), _create_risk_log=Mock(),
                                    send_token_refresh_notification=AsyncMock())
        self.type = SimpleNamespace(acquire_auth_recovery_lock=Mock(return_value=(True, None)),
                                    renew_auth_recovery_lock=Mock(return_value=True),
                                    release_auth_recovery_lock=Mock())
        self.patch = patch.dict('sys.modules', {'db_manager': SimpleNamespace(db_manager=self.db),
                                               'XianyuAutoAsync': SimpleNamespace(XianyuLive=self.type)})
        self.patch.start()

    async def asyncTearDown(self):
        self.patch.stop()
        self.db.conn.close()

    async def test_token_expiry_rotates_signature_then_succeeds(self):
        self.responses = [({'ret': ['FAIL_SYS_TOKEN_EXPIRED']}, {'Set-Cookie': '_m_h5_tk=newsign_9999999999999; Domain=.goofish.com; Path=/'}),
                          ({'ret': ['SUCCESS::调用成功'], 'data': {'accessToken': 'valid'}}, {})]
        with patch('utils.auth_runtime.asyncio.sleep', new=AsyncMock()):
            self.assertEqual(await refresh(self.live), 'valid')
        self.assertEqual(len(self.calls), 2)
        self.assertNotEqual(self.calls[0]['params']['sign'], self.calls[1]['params']['sign'])
        self.assertIn('_m_h5_tk=newsign_', self.calls[1]['headers']['cookie'])
        self.assertEqual(self.live._auth_snapshot_version, 2)

    async def test_keepalive_token_empty_rotates_signing_pair_then_succeeds(self):
        self.responses = [
            (
                {'ret': ['FAIL_SYS_TOKEN_EMPTY::令牌为空']},
                {'Set-Cookie': [
                    '_m_h5_tk=newsign_9999999999999; Domain=.goofish.com; Path=/',
                    '_m_h5_tk_enc=newpair; Domain=.goofish.com; Path=/',
                ]},
            ),
            ({'ret': ['SUCCESS::调用成功'], 'data': {'userId': '123'}}, {}),
        ]

        with patch('utils.auth_runtime.asyncio.sleep', new=AsyncMock()):
            self.assertTrue(await refresh(self.live, keepalive=True))

        self.assertEqual(len(self.calls), 2)
        self.assertNotEqual(self.calls[0]['params']['sign'], self.calls[1]['params']['sign'])
        self.assertIn('_m_h5_tk=newsign_', self.calls[1]['headers']['cookie'])
        self.assertIn('_m_h5_tk_enc=newpair', self.calls[1]['headers']['cookie'])
        self.assertEqual(self.live.last_session_keepalive_status, 'success')
        self.assertEqual(self.live._auth_snapshot_version, 2)

    async def test_session_expiry_stops_without_relogin_or_repeat_requests(self):
        self.responses = [({'ret': ['FAIL_SYS_SESSION_EXPIRED']}, {})]
        self.assertIsNone(await refresh(self.live))
        self.assertIsNone(await refresh(self.live))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.live.last_token_refresh_status, 'verification_pending_manual')
        self.assertEqual(self.store.read('account')[0], 1)
        self.live.send_token_refresh_notification.assert_awaited_once()
        notification = self.live.send_token_refresh_notification.await_args
        self.assertIn('故障链路: Token 刷新', notification.args[0])
        self.assertIn('Session 过期', notification.args[0])
        self.assertEqual(notification.args[1], 'cookie_expired')
        self.assertEqual(notification.kwargs['title'], '⚠️ 闲鱼账号链路失效')

    def add_long_term_login(self):
        candidate = snapshot()
        candidate.records[('havana_lgc2_77', '.goofish.com', '/')] = dict(
            name='havana_lgc2_77', value='long-term-login', domain='.goofish.com', path='/',
        )
        self.live._auth_snapshot_version = self.store.commit('account', 1, candidate, '123', 1,
                                                             {'user_agent': 'actual-browser'})

    def passport_success(self, *extra_cookies):
        return (
            {'content': {'success': True, 'data': {'resultCode': 100, 'processFinished': True}}, 'hasError': False},
            {'Set-Cookie': ['cookie2=renewed; Domain=.goofish.com; Path=/', *extra_cookies]},
        )

    async def test_expired_session_renews_and_validates_without_pausing_or_notifying(self):
        self.add_long_term_login()
        self.live.current_token = 'existing-message-token'
        self.live.last_token_refresh_status = 'success'
        self.live._http_proxy_url = 'http://127.0.0.1:8888'
        self.responses = [
            ({'ret': ['FAIL_SYS_SESSION_EXPIRED']},
             {'Set-Cookie': 'cookie2=; Domain=.goofish.com; Path=/; Max-Age=0'}),
            self.passport_success(),
            ({'ret': ['SUCCESS::调用成功'], 'data': {'userId': '123'}}, {}),
        ]
        self.assertTrue(await refresh(self.live, keepalive=True))
        self.assertEqual(self.urls[1], 'https://passport.goofish.com/newlogin/hasLogin.do')
        self.assertIn('havana_lgc2_77=long-term-login', self.calls[1]['headers']['cookie'])
        self.assertEqual(self.calls[1]['data']['ltl'], 'true')
        self.assertEqual(self.calls[1]['headers']['user-agent'], 'actual-browser')
        self.assertEqual(self.calls[1]['proxy'], 'http://127.0.0.1:8888')
        self.assertFalse(self.calls[1]['allow_redirects'])
        self.assertIn('cookie2=renewed', self.calls[2]['headers']['cookie'])
        self.assertEqual(self.live.current_token, 'existing-message-token')
        self.assertEqual(self.live.last_token_refresh_status, 'success')
        self.assertEqual(self.live.last_session_keepalive_status, 'success')
        self.assertEqual(self.live.last_session_renew_status, 'success')
        self.assertEqual(self.store.read('account')[1].values()['cookie2'], 'renewed')
        self.assertEqual(self.live._auth_snapshot_version, 3)
        self.live._create_risk_log.assert_not_called()
        self.live.send_token_refresh_notification.assert_not_awaited()
        self.assertEqual(self.live._set_runtime_cookie_state.call_args.kwargs['source'],
                         'unified_auth_session_renewal')

    async def test_session_renewal_at_last_attempt_gets_a_signing_retry_budget(self):
        self.add_long_term_login()
        self.responses = [
            ({'ret': ['FAIL_SYS_TOKEN_EXPIRED']}, {}),
            ({'ret': ['FAIL_SYS_TOKEN_EXPIRED']}, {}),
            ({'ret': ['FAIL_SYS_SESSION_EXPIRED']}, {}),
            self.passport_success(),
            ({'ret': ['FAIL_SYS_TOKEN_EMPTY']},
             {'Set-Cookie': '_m_h5_tk=newsign_9999999999999; Domain=.goofish.com; Path=/'}),
            ({'ret': ['SUCCESS::调用成功'], 'data': {'accessToken': 'fresh-message-token'}}, {}),
        ]
        with patch('utils.auth_runtime.asyncio.sleep', new=AsyncMock()):
            self.assertEqual(await refresh(self.live), 'fresh-message-token')
        self.assertEqual(len(self.calls), 6)
        self.assertEqual(self.urls.count('https://passport.goofish.com/newlogin/hasLogin.do'), 1)
        self.assertNotEqual(self.calls[-2]['params']['sign'], self.calls[-1]['params']['sign'])
        self.live.send_token_refresh_notification.assert_not_awaited()

    async def test_renewal_does_not_repeat_when_new_session_is_rejected(self):
        self.add_long_term_login()
        self.responses = [({'ret': ['FAIL_SYS_SESSION_EXPIRED']}, {}), self.passport_success(),
                          ({'ret': ['FAIL_SYS_SESSION_EXPIRED']}, {})]
        self.assertIsNone(await refresh(self.live, keepalive=True))
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.store.read('account')[1].values()['cookie2'], 'session')
        self.assertEqual(self.live.last_session_renew_status, 'validation_failed')
        self.live.send_token_refresh_notification.assert_awaited_once()

    async def test_dedicated_browser_recovers_expired_session_after_http_renewal(self):
        profile = {'profile_key': 'dedicated'}
        self.live._auth_snapshot_version = self.store.commit('account', 1, snapshot(), '123', 1, profile)
        self.responses = [({'ret': ['FAIL_SYS_SESSION_EXPIRED']}, {}),
                          ({'ret': ['SUCCESS::调用成功'], 'data': {'accessToken': 'verified'}}, {})]
        candidate = {
            'identity': '123', 'snapshot': snapshot(value='renewed'),
            'browser_identity': {**profile, 'device_id': 'new-device'}, 'token': 'browser-token',
        }
        with patch('utils.auth_runtime.renew_from_dedicated_browser', AsyncMock(return_value=candidate)) as browser:
            self.assertEqual(await refresh(self.live), 'verified')
        browser.assert_awaited_once()
        self.assertEqual(self.store.read('account')[1].values()['cookie2'], 'renewed')
        self.assertEqual(json.loads(self.calls[-1]['data']['data'])['deviceId'], 'new-device')
        self.assertEqual(self.live._set_runtime_cookie_state.call_args.kwargs['source'], 'dedicated_browser_renewal')
        self.live.send_token_refresh_notification.assert_not_awaited()

    async def test_dedicated_browser_needs_login_without_waking_daily_chrome(self):
        from utils.auth_browser import DedicatedLoginRequired
        self.live._auth_snapshot_version = self.store.commit(
            'account', 1, snapshot(), '123', 1, {'profile_key': 'dedicated'},
        )
        self.responses = [({'ret': ['FAIL_SYS_SESSION_EXPIRED']}, {})]
        browser = AsyncMock(side_effect=DedicatedLoginRequired('需要验证'))
        wake = AsyncMock()
        with patch('utils.auth_runtime.renew_from_dedicated_browser', browser), \
             patch('utils.browser_cookie_sync.wake_paired_browser', wake):
            self.assertIsNone(await refresh(self.live))
            self.assertIsNone(await refresh(self.live))
        browser.assert_awaited_once()
        wake.assert_not_awaited()
        self.assertEqual(self.store.read('account')[0], 2)
        self.live.send_token_refresh_notification.assert_awaited_once()

    async def test_passport_rejection_or_wrong_identity_preserves_original_session(self):
        self.add_long_term_login()
        for response in [
            ({'content': {'success': False, 'data': {'resultCode': 400}}}, {}),
            self.passport_success('unb=456; Domain=.goofish.com; Path=/'),
            (['unexpected-response'], {}),
        ]:
            with self.subTest(response=response):
                self.live._unified_auth_retry_at = 0
                self.responses = [({'ret': ['FAIL_SYS_SESSION_EXPIRED']}, {}), response]
                self.assertIsNone(await refresh(self.live, keepalive=True))
                self.assertEqual(self.store.read('account')[1].values()['cookie2'], 'session')
        self.assertEqual(len(self.calls), 6)

    async def test_passport_success_still_requires_business_api_validation(self):
        self.add_long_term_login()
        self.responses = [({'ret': ['FAIL_SYS_SESSION_EXPIRED']}, {}), self.passport_success(),
                          ({'ret': ['FAIL_SYS_USER_VALIDATE']}, {})]
        self.assertIsNone(await refresh(self.live))
        self.assertEqual(self.store.read('account')[0], 2)
        self.live._set_runtime_cookie_state.assert_not_called()
        self.assertEqual(self.live.last_session_renew_status, 'validation_failed')

    async def test_passport_temporary_failure_retries_later_without_manual_pause(self):
        self.add_long_term_login()
        self.live.last_token_refresh_status = 'success'
        self.responses = [({'ret': ['FAIL_SYS_SESSION_EXPIRED']}, {}), ({}, {}, 503)]
        self.assertIsNone(await refresh(self.live, keepalive=True))
        self.assertEqual(self.live.last_session_keepalive_status, 'network_failed')
        self.assertEqual(self.live.last_token_refresh_status, 'success')
        self.assertLess(self.live._unified_auth_retry_at, float('inf'))
        self.live.send_token_refresh_notification.assert_not_awaited()
        self.live._create_risk_log.assert_not_called()
        self.assertIsNone(await refresh(self.live, keepalive=True))
        self.assertEqual(len(self.calls), 2)

    async def test_challenge_does_not_attempt_long_term_login(self):
        self.add_long_term_login()
        self.responses = [({'ret': ['FAIL_SYS_USER_VALIDATE']}, {})]
        self.assertIsNone(await refresh(self.live))
        self.assertEqual(len(self.calls), 1)
        self.live.send_token_refresh_notification.assert_awaited_once()

    async def test_lost_recovery_lock_stops_before_request_and_releases_lease(self):
        self.type.renew_auth_recovery_lock.return_value = False
        self.assertIsNone(await refresh(self.live))
        self.assertEqual(self.calls, [])
        self.assertTrue(self.store.acquire('account:account', 'next'))

    async def test_late_renewal_cannot_overwrite_a_new_login(self):
        self.add_long_term_login()
        original_post = self.live.session.post
        def post(url, **kwargs):
            if len(self.calls) == 2:
                self.store.commit('account', 1, snapshot(value='new-login'), '123', 2)
            return original_post(url, **kwargs)
        self.live.session.post = post
        self.responses = [({'ret': ['FAIL_SYS_SESSION_EXPIRED']}, {}), self.passport_success(),
                          ({'ret': ['SUCCESS::调用成功']}, {})]
        self.assertIsNone(await refresh(self.live, keepalive=True))
        self.assertEqual(self.live.last_token_refresh_status, 'session_superseded')
        self.assertEqual(self.store.read('account')[1].values()['cookie2'], 'new-login')
        self.live._set_runtime_cookie_state.assert_not_called()

    async def test_unvalidated_renewal_does_not_report_success_or_exceed_retry_budget(self):
        self.add_long_term_login()
        self.responses = [({'ret': ['FAIL_SYS_SESSION_EXPIRED']}, {}), self.passport_success(),
                          *[({'ret': ['FAIL_SYS_TOKEN_EXPIRED']}, {})] * 3]
        with patch('utils.auth_runtime.asyncio.sleep', new=AsyncMock()):
            self.assertIsNone(await refresh(self.live))
        self.assertEqual(len(self.calls), 5)
        self.assertEqual(self.live.last_session_renew_status, 'validation_failed')
        self.assertEqual(self.store.read('account')[0], 2)
        self.live.send_token_refresh_notification.assert_not_awaited()

    async def test_cancelled_renewal_releases_locks_without_saving(self):
        self.add_long_term_login()
        self.responses = [({'ret': ['FAIL_SYS_SESSION_EXPIRED']}, {})]
        with patch('utils.auth_runtime.renew_login_session', new=AsyncMock(side_effect=asyncio.CancelledError)):
            with self.assertRaises(asyncio.CancelledError):
                await refresh(self.live)
        self.type.release_auth_recovery_lock.assert_called_once()
        self.assertTrue(self.store.acquire('account:account', 'next'))
        self.assertEqual(self.store.read('account')[0], 2)
        self.live.send_token_refresh_notification.assert_not_awaited()

    async def test_user_verification_stops_and_preserves_cookie(self):
        self.responses = [({'ret': ['FAIL_SYS_USER_VALIDATE']}, {'Set-Cookie': 'cookie2=bad; Domain=.goofish.com; Path=/'})]
        self.assertIsNone(await refresh(self.live))
        self.assertEqual(self.store.read('account')[1].values()['cookie2'], 'session')
        self.live.send_token_refresh_notification.assert_awaited_once()
        notification = self.live.send_token_refresh_notification.await_args
        self.assertIn('结果: 需要人工验证', notification.args[0])
        self.assertIn('人工身份验证', notification.args[0])
        self.assertEqual(notification.args[1], 'cookie_expired')

    async def test_network_failure_does_not_send_cookie_expiry_notification(self):
        self.responses = [({'ret': ['FAIL_SYS_TOKEN_EXPIRED']}, {})] * 3
        with patch('utils.auth_runtime.asyncio.sleep', new=AsyncMock()):
            self.assertIsNone(await refresh(self.live))
        self.live.send_token_refresh_notification.assert_not_awaited()

    async def test_unknown_keepalive_only_marks_session_and_creates_safe_log(self):
        self.live.last_token_refresh_status = 'success'
        self.live.last_session_keepalive_status = 'success'
        self.responses = [({'ret': ['FAIL_NEW_PLATFORM_CODE::private detail']}, {})]

        self.assertIsNone(await refresh(self.live, keepalive=True))

        self.assertEqual(self.live.last_token_refresh_status, 'success')
        self.assertEqual(self.live.last_session_keepalive_status, 'unknown')
        self.assertIn('FAIL_NEW_PLATFORM_CODE', self.live.last_session_keepalive_error_message)
        self.live._create_risk_log.assert_called_once_with(
            event_type='cookie_refresh',
            session_id=unittest.mock.ANY,
            trigger_scene='session_keepalive',
            result_code='unknown_auth_response',
            event_description=self.live.last_session_keepalive_error_message,
            event_meta={'safe_result_codes': ['FAIL_NEW_PLATFORM_CODE']},
            processing_status='failed',
        )

    async def test_unknown_token_refresh_does_not_mark_session(self):
        self.live.last_session_keepalive_status = 'success'
        self.responses = [({'ret': ['FAIL_NEW_TOKEN_CODE']}, {})]

        self.assertIsNone(await refresh(self.live))

        self.assertEqual(self.live.last_token_refresh_status, 'unknown')
        self.assertEqual(self.live.last_session_keepalive_status, 'success')

    async def test_existing_login_lease_prevents_background_request(self):
        self.live.last_token_refresh_status = 'success'
        self.store.acquire('account:account', 'manual')
        self.assertIsNone(await refresh(self.live))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.live.last_token_refresh_status, 'success')

    async def test_recovery_lock_contention_preserves_token_status(self):
        self.live.last_token_refresh_status = 'success'
        self.type.acquire_auth_recovery_lock.return_value = (False, None)
        self.assertIsNone(await refresh(self.live))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.live.last_token_refresh_status, 'success')
        self.assertTrue(self.store.acquire('account:account', 'next'))

    async def test_superseded_worker_never_sends_new_session_request(self):
        self.store.commit('account', 1, snapshot(value='new'), '123', 1)
        self.assertIsNone(await refresh(self.live))
        self.assertEqual(self.calls, [])

    async def test_retry_budget_bounds_persistent_token_expiry(self):
        self.responses = [({'ret': ['FAIL_SYS_TOKEN_EXPIRED']}, {})] * 3
        with patch('utils.auth_runtime.asyncio.sleep', new=AsyncMock()):
            self.assertIsNone(await refresh(self.live))
        self.assertEqual(len(self.calls), 3)

        self.assertIsNone(await refresh(self.live))
        self.assertEqual(len(self.calls), 3)

    async def test_business_response_updates_current_cookie_with_attributes(self):
        updated = apply_business_cookies(self.live, {'Set-Cookie': 'cookie2=rotated; Domain=.goofish.com; Path=/'},
                                         'https://h5api.m.goofish.com/h5/item/1.0/', 1)
        self.assertTrue(updated)
        self.assertEqual(self.store.read('account')[1].values()['cookie2'], 'rotated')

    async def test_business_response_from_previous_login_is_discarded(self):
        self.store.commit('account', 1, snapshot(value='new-login'), '123', 1)
        self.assertFalse(apply_business_cookies(self.live, {'Set-Cookie': 'cookie2=old; Domain=.goofish.com; Path=/'},
                                               'https://h5api.m.goofish.com/h5/item/1.0/', 1))
        self.assertEqual(self.store.read('account')[1].values()['cookie2'], 'new-login')

    async def test_standalone_account_service_uses_versioned_cookie_handoff(self):
        url = 'https://h5api.m.goofish.com/h5/rate/1.0/'
        cookie, version = request_account_cookie_context('account', url, 'stale=fallback')
        self.assertEqual(version, 1)
        self.assertIn('cookie2=session', cookie)

        with patch('utils.auth_business._resolve_live_instance', return_value=None):
            self.assertTrue(commit_account_response_cookie_context(
                'account',
                {'Set-Cookie': 'cookie2=rotated; Domain=.goofish.com; Path=/'},
                url,
                version,
            ))
        self.assertEqual(self.store.read('account')[1].values()['cookie2'], 'rotated')

    async def test_standalone_late_response_cannot_overwrite_new_login(self):
        url = 'https://h5api.m.goofish.com/h5/rate/1.0/'
        _, old_version = request_account_cookie_context('account', url)
        self.store.commit('account', 1, snapshot(value='new-login'), '123', old_version)
        with patch('utils.auth_business._resolve_live_instance', return_value=None):
            self.assertFalse(commit_account_response_cookie_context(
                'account',
                {'Set-Cookie': 'cookie2=late-old; Domain=.goofish.com; Path=/'},
                url,
                old_version,
            ))
        self.assertEqual(self.store.read('account')[1].values()['cookie2'], 'new-login')

    async def test_runtime_cookie_header_commit_preserves_attributes_and_advances_version(self):
        live = SimpleNamespace(
            cookie_id='account',
            user_id=1,
            _auth_snapshot_version=1,
            _set_runtime_cookie_state=Mock(),
        )
        with patch('utils.auth_business._resolve_live_instance', return_value=live):
            self.assertTrue(commit_account_cookie_header_context(
                'account',
                'unb=123; cookie2=browser-refresh; _m_h5_tk=rotated',
                1,
                live=live,
            ))
        version, current, _, _ = self.store.read('account')
        self.assertEqual(version, 2)
        self.assertEqual(current.values()['cookie2'], 'browser-refresh')
        self.assertEqual(live._auth_snapshot_version, 2)
        live._set_runtime_cookie_state.assert_called_once()

    async def test_stale_runtime_cookie_header_cannot_overwrite_new_login(self):
        self.store.commit('account', 1, snapshot(value='new-login'), '123', 1)
        with patch('utils.auth_business._resolve_live_instance', return_value=None):
            self.assertFalse(commit_account_cookie_header_context(
                'account',
                'unb=123; cookie2=late-browser-refresh; _m_h5_tk=old',
                1,
            ))
        self.assertEqual(self.store.read('account')[1].values()['cookie2'], 'new-login')


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = FakeDB()
        self.manager = SimpleNamespace(loop=asyncio.get_running_loop(), cookie_status={}, live_instances={})
        self.manager.replace_verified_cookie = AsyncMock(side_effect=self.connect)
        self.live = SimpleNamespace(acquire_auth_recovery_lock=Mock(return_value=(True, None)),
            renew_auth_recovery_lock=Mock(return_value=True), release_auth_recovery_lock=Mock(),
            clear_password_login_failure_backoff=Mock(), clear_init_auth_failure_state=Mock(),
            clear_qr_login_grace=Mock(), cache_auth_prewarmed_token=Mock())
        self.patcher = patch.dict('sys.modules', {'XianyuAutoAsync': SimpleNamespace(XianyuLive=self.live)})
        self.patcher.start()
        self.dispatch_mock = AsyncMock(return_value=True)
        self.notification_patcher = patch(
            'utils.notification_dispatcher.dispatch_account_notifications',
            self.dispatch_mock,
        )
        self.notification_patcher.start()
        self.service = None

    async def asyncTearDown(self):
        if self.service:
            await self.service.shutdown()
        self.notification_patcher.stop()
        self.patcher.stop()
        self.db.conn.close()

    async def connect(self, cid, *_):
        self.manager.live_instances[cid] = SimpleNamespace(auth_registration_confirmed=True, ws=SimpleNamespace(closed=False))

    def successful_browser(self, *args):
        return dict(snapshot=snapshot(), identity='123', token='valid', browser_identity={'user_agent': 'real-browser'})

    async def test_password_saved_and_success_waits_for_handoff(self):
        self.service = AuthService(self.db, lambda: self.manager, self.successful_browser)
        result = await self.service.start(1, 'password', 'account', account='name', password='secret')
        job = self.service.jobs[result['session_id']]
        self.assertNotEqual(job.state, 'success')
        await job.task
        self.assertEqual(job.state, 'success')
        self.assertTrue(job.committed)
        self.assertEqual(self.db.get_cookie_details('account')['username'], 'name')
        self.assertEqual(self.db.get_cookie_details('account')['password'], 'encrypted:secret')
        self.manager.replace_verified_cookie.assert_awaited_once()
        self.assertEqual(self.db.auth_recovery_calls[0][1]['trigger_scene'], 'password_login')

    async def test_extension_recovery_records_browser_sync_success(self):
        SessionStore(self.db).commit('account', 1, snapshot(), '123', 0)
        self.service = AuthService(self.db, lambda: self.manager, self.successful_browser)
        candidate = self.successful_browser()
        with patch('utils.browser_cookie_sync.validate_candidate', AsyncMock(return_value=candidate)):
            result = await self.service.start(
                1,
                'extension',
                'account',
                candidate_snapshot=snapshot(),
                browser_metadata={'user_agent': 'fixture'},
            )
            await self.service.jobs[result['session_id']].task
        self.assertEqual(self.service.jobs[result['session_id']].state, 'success')
        self.assertEqual(self.db.auth_recovery_calls[-1][1]['trigger_scene'], 'browser_cookie_sync')
        self.assertTrue(
            self.db.auth_recovery_calls[-1][1]['recovery_session_id'].startswith('unified:auth_')
        )
        self.dispatch_mock.assert_awaited_once()
        recovery_notification = self.dispatch_mock.await_args
        self.assertIn('此前故障: 会话保活失败', recovery_notification.args[1])
        self.assertIn('恢复方式: 浏览器 Cookie 同步', recovery_notification.args[1])
        self.assertIn('消息连接已恢复', recovery_notification.args[1])
        self.assertEqual(recovery_notification.kwargs['title'], '✅ 闲鱼账号链路已恢复')
        self.assertEqual(recovery_notification.kwargs['notification_type'], 'cookie_recovered')

    async def test_duplicate_reuses_job_cancel_waits_for_browser_cleanup(self):
        started, release = threading.Event(), threading.Event()
        def browser(job, *_):
            started.set()
            release.wait(2)
            return self.successful_browser()
        self.service = AuthService(self.db, lambda: self.manager, browser)
        first = await self.service.start(1, 'qr', 'account')
        second = await self.service.start(1, 'qr', 'account')
        self.assertEqual(first['session_id'], second['session_id'])
        await asyncio.to_thread(started.wait, 2)
        self.service.cancel_job(first['session_id'], 1)
        third = await self.service.start(1, 'qr', 'account')
        self.assertEqual(first['session_id'], third['session_id'])
        release.set()
        await self.service.jobs[first['session_id']].task
        self.assertEqual(self.service.store.read('account')[0], 0)
        self.assertEqual(self.service.get(first['session_id'], 1)['status'], 'cancelled')

    async def test_cross_user_cannot_read_or_cancel(self):
        self.service = AuthService(self.db, lambda: self.manager, self.successful_browser)
        result = await self.service.start(1, 'qr', 'account')
        self.assertEqual(self.service.get(result['session_id'], 2)['status'], 'not_found')
        self.assertFalse(self.service.cancel_job(result['session_id'], 2)['success'])
        await self.service.jobs[result['session_id']].task

    async def test_import_rejects_different_identity_without_browser(self):
        runner = Mock()
        self.service = AuthService(self.db, lambda: self.manager, runner)
        self.service.store.commit('account', 1, snapshot(), '123', 0)
        result = await self.service.start(1, 'import', 'account', cookie='unb=456; cookie2=bad')
        self.assertFalse(result['success'])
        runner.assert_not_called()

    async def test_background_renewal_requires_a_previously_bound_profile(self):
        self.service = AuthService(self.db, lambda: self.manager, self.successful_browser)
        self.service.store.commit('account', 1, snapshot(), '123', 0)
        self.assertFalse((await self.service.start(1, 'background_renewal', 'account'))['success'])
        self.assertTrue(self.service.store.acquire('account:account', 'fixture'))

    async def test_manual_background_renewal_reports_online_after_registration(self):
        profile = {'profile_key': 'dedicated'}
        candidate = {**self.successful_browser(), 'browser_identity': profile}
        runner = Mock(return_value=candidate)
        self.service = AuthService(self.db, lambda: self.manager, runner)
        self.service.store.commit('account', 1, snapshot(), '123', 0, profile)
        started = await self.service.start(1, 'background_renewal', 'account')
        job = self.service.jobs[started['session_id']]
        self.assertFalse(job.public()['account_info']['online'])
        await job.task
        self.assertEqual(runner.call_args.args[0].profile_key, 'dedicated')
        self.assertTrue(job.public()['account_info']['online'])
        self.assertIn('专用浏览器已关闭', job.message)
        self.manager.replace_verified_cookie.assert_awaited_once()

    async def test_validated_cookie_without_runtime_does_not_report_online(self):
        self.service = AuthService(self.db, lambda: None, self.successful_browser)
        result = await self.service.start(1, 'qr', 'account')
        job = self.service.jobs[result['session_id']]
        await job.task
        self.assertTrue(job.committed)
        self.assertEqual(job.state, 'failed')
        self.assertFalse(job.public()['account_info']['online'])

    async def test_interrupted_job_after_restart_is_not_stuck_processing(self):
        from utils.auth_service import AuthJob
        self.service = AuthService(self.db, lambda: self.manager, self.successful_browser)
        job = AuthJob(1, 'account', 'qr')
        self.service._record(job)
        result = self.service.get(job.id, 1)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('中断', result['message'])
        self.assertEqual(self.service.get(job.id, 2)['status'], 'not_found')


if __name__ == '__main__':
    unittest.main()
