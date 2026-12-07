"""Bounded session maintenance with an optional headless dedicated browser."""
import asyncio
import json
import time
import secrets
from pathlib import Path

import aiohttp
from loguru import logger
from utils.auth_state import (
    CookieSnapshot,
    SessionStore,
    StaleSession,
    classify,
    safe_result_codes,
    token_from,
)


async def renew_login_session(live, snapshot, identity, browser_identity):
    """Use the site's existing long-term login, then require MTop validation.

    The returned candidate is never saved here.  The caller owns the account
    lease and must validate it against the original business API before commit.
    This does not enter a password, solve a challenge, or open a browser.
    """
    url = 'https://passport.goofish.com/newlogin/hasLogin.do'
    candidate = CookieSnapshot(snapshot.records.values())
    values = candidate.values(url)
    # A short session or signing token alone cannot re-establish a login.
    if not any(value for name, value in values.items()
               if name.startswith('havana_lgc2_') or name == 'cookie3_bak'):
        return 'session_expired', None
    data = dict(
        hid=identity, ltl='true', appName='xianyu', appEntrance='web',
        _csrf_token=values.get('XSRF-TOKEN', ''), umidToken='',
        hsiz=values.get('cookie2', ''), bizParams='taobaoBizLoginFrom=web',
        mainPage='false', isMobile='false', lang='zh_CN', returnUrl='',
        fromSite='77', isIframe='true', documentReferer='https://www.goofish.com/',
        defaultView='hasLogin', umidTag='SERVER', deviceId=values.get('cna', ''),
    )
    headers = {
        'cookie': candidate.header(url), 'origin': 'https://www.goofish.com',
        'referer': 'https://www.goofish.com/',
        'content-type': 'application/x-www-form-urlencoded',
    }
    if browser_identity.get('user_agent'):
        headers['user-agent'] = browser_identity['user_agent']
    kwargs = {}
    if getattr(live, '_http_proxy_url', None):
        kwargs['proxy'] = live._http_proxy_url
    try:
        async with live.session.post(
            url, params={'appName': 'xianyu', 'fromSite': '77'}, data=data,
            headers=headers, timeout=aiohttp.ClientTimeout(total=15),
            allow_redirects=False, **kwargs,
        ) as response:
            if response.status == 429 or response.status >= 500:
                return 'network_failed', None
            if response.status != 200:
                return 'session_expired', None
            payload = await response.json(content_type=None)
            candidate.update_response(response.headers, url)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        return 'network_failed', None
    if not isinstance(payload, dict):
        return 'session_expired', None
    if classify(payload) == 'verification_required':
        return 'verification_required', None
    content = payload.get('content') or {}
    if not isinstance(content, dict):
        return 'session_expired', None
    result = content.get('data') or {}
    if not isinstance(result, dict):
        return 'session_expired', None
    if (payload.get('hasError') is not True and content.get('success') is True
            and result.get('processFinished') is True
            and str(result.get('resultCode')) == '100'
            and candidate.values().get('unb') == identity
            and candidate.values().get('cookie2')):
        return 'success', candidate
    return 'session_expired', None


async def renew_from_dedicated_browser(live, identity, profile_key, proxy):
    from utils.auth_browser import run_browser
    from utils.auth_service import AuthJob

    job = AuthJob(live.user_id, live.cookie_id, 'background_renewal',
                  expected_identity=identity, profile_key=profile_key)
    worker = asyncio.create_task(asyncio.to_thread(
        run_browser, job, Path(__file__).resolve().parents[1], proxy,
    ))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        job.cancel.set()
        await asyncio.gather(worker, return_exceptions=True)
        raise


def apply_business_cookies(live, headers, url, request_version):
    """A late business response cannot overwrite a newly authenticated session."""
    from utils.auth_business import commit_account_response_cookie_context
    return commit_account_response_cookie_context(
        live.cookie_id,
        headers,
        url,
        request_version,
        live=live,
    )


async def refresh(live, *, keepalive=False):
    from db_manager import db_manager
    from utils.xianyu_utils import generate_sign
    from XianyuAutoAsync import XianyuLive
    owner = 'runtime:' + secrets.token_urlsafe(12)
    store = SessionStore(db_manager)
    lease_key = 'account:' + live.cookie_id
    if not store.acquire(lease_key, owner):
        return None
    acquired, _ = XianyuLive.acquire_auth_recovery_lock(live.cookie_id, owner)
    if not acquired:
        store.release(lease_key, owner)
        return None
    try:
        cooldown = getattr(live, '_unified_auth_retry_at', 0)
        if time.monotonic() < cooldown:
            return None
        if keepalive:
            live.last_session_keepalive_attempt_time = time.time()
        else:
            live.last_token_refresh_attempt_time = time.time()
        version, snapshot, identity, browser_identity = store.read(live.cookie_id)
        if snapshot is None:
            details = db_manager.get_cookie_details(live.cookie_id) or {}
            snapshot = CookieSnapshot.from_header(details.get('value') or live.cookies_str)
            identity = snapshot.values().get('unb')
            if identity != getattr(live, 'myid', identity):
                live.last_token_refresh_status = 'session_superseded'
                return None
        # A superseded worker must not request or save with the new session.
        expected_version = getattr(live, '_auth_snapshot_version', version)
        if expected_version != version:
            live.last_token_refresh_status = 'session_superseded'
            return None
        api = 'mtop.taobao.idlemessage.pc.loginuser.get' if keepalive else 'mtop.taobao.idlemessage.pc.login.token'
        url = f'https://h5api.m.goofish.com/h5/{api}/1.0/'
        if not live.session or live.session.closed:
            await live.create_session()
        attempt = 0
        renewed_session = False
        renewal_attempted = False
        dedicated_profile = browser_identity.get('profile_key')
        dedicated_attempted = False
        renewed_via_browser = False
        initial_records = [dict(r) for r in snapshot.records.values()]
        while attempt < 3:
            # A renewal plus signing retries can outlive the original lease.
            # Never continue on behalf of a newer interactive login owner.
            # Always verify in-memory recovery lock; only re-write SQLite lease on retry/renewal.
            if not XianyuLive.renew_auth_recovery_lock(live.cookie_id, owner) or (
                (attempt > 0 or renewed_session) and not store.acquire(lease_key, owner)
            ):
                live.last_token_refresh_status = 'session_superseded'
                if renewed_session:
                    live.last_session_renew_status = 'session_superseded'
                return None
            device_id = (browser_identity.get('device_id') if renewed_via_browser else None) or live.device_id
            data = '{}' if keepalive else json.dumps({'appKey': '444e9908a51d1cb236a27862abc769c9', 'deviceId': device_id}, separators=(',', ':'))
            ts = str(int(time.time() * 1000))
            values = snapshot.values(url)
            signing_token = values.get('_m_h5_tk', '').split('_')[0]
            params = dict(jsv='2.7.2', appKey='34839810', t=ts, v='1.0', type='originaljson',
                          accountSite='xianyu', dataType='json', api=api, sessionOption='AutoLoginOnly',
                          sign=generate_sign(ts, signing_token, data))
            headers = {'cookie': snapshot.header(url), 'origin': 'https://www.goofish.com',
                       'referer': 'https://www.goofish.com/', 'content-type': 'application/x-www-form-urlencoded'}
            if browser_identity.get('user_agent'):
                headers['user-agent'] = browser_identity['user_agent']
            kwargs = {}
            if getattr(live, '_http_proxy_url', None):
                kwargs['proxy'] = live._http_proxy_url
            try:
                async with live.session.post(url, params=params, data={'data': data}, headers=headers,
                                             timeout=aiohttp.ClientTimeout(total=15), **kwargs) as response:
                    if response.status == 429 or response.status >= 500:
                        raise aiohttp.ClientError('temporary upstream failure')
                    payload = await response.json(content_type=None)
                    snapshot.update_response(response.headers, url)
                state = classify(payload)
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                state = 'network_failed'
                payload = {}
            if state == 'success' and (keepalive or token_from(payload)):
                if snapshot.values().get('unb') != identity:
                    state = 'session_expired'
                else:
                    snapshot_changed = renewed_session or renewed_via_browser or version == 0 or (
                        [dict(r) for r in snapshot.records.values()] != initial_records
                    )
                    if snapshot_changed:
                        try:
                            version = store.commit(live.cookie_id, live.user_id, snapshot, identity, version, browser_identity, lease_owner=owner)
                        except StaleSession:
                            live.last_token_refresh_status = 'session_superseded'
                            if renewed_session:
                                live.last_session_renew_status = 'session_superseded'
                            return None
                    live._auth_snapshot_version = version
                    if renewed_via_browser:
                        live._auth_browser_identity = browser_identity
                        live.device_id = device_id
                    if snapshot_changed:
                        live._set_runtime_cookie_state(
                            cookies_str=snapshot.header('https://www.goofish.com/im'),
                            source=('dedicated_browser_renewal' if renewed_via_browser else
                                    'unified_auth_session_renewal' if renewed_session else 'unified_auth'),
                        )
                    if renewed_session:
                        live.last_session_renew_time = time.time()
                        live.last_session_renew_status = 'success'
                        method = '专用浏览器后台续登' if renewed_via_browser else '长期登录凭证续登'
                        logger.info(f'【{live.cookie_id}】{method}成功，接口已通过验证')
                        retry_pending = getattr(live, '_schedule_pending_platform_confirm_retry', None)
                        if callable(retry_pending):
                            retry_pending('登录会话续登成功')
                    if keepalive:
                        live.last_session_keepalive_status = 'success'
                        live.last_session_keepalive_error_message = None
                        live.last_session_keepalive_time = time.time()
                        db_manager.record_auth_recovery_success(
                            live.cookie_id,
                            trigger_scene='session_keepalive',
                            recovery_session_id=owner,
                            event_description='登录会话已通过后续 Session 保活恢复',
                            processing_result='Session 保活验证成功',
                        )
                        return True
                    live.current_token = token_from(payload)
                    live.last_token_refresh_time = time.time()
                    live.last_token_refresh_status = 'success'
                    live.last_token_refresh_error_message = None
                    db_manager.record_auth_recovery_success(
                        live.cookie_id,
                        trigger_scene='token_refresh',
                        recovery_session_id=owner,
                        event_description='登录会话已通过后续 Token 刷新恢复',
                        processing_result='Token 刷新验证成功',
                    )
                    return live.current_token
            if state == 'session_expired' and not renewal_attempted:
                renewal_attempted = True
                logger.info(f'【{live.cookie_id}】登录会话已过期，尝试通过已有长期登录凭证续登')
                renewal_state, candidate = await renew_login_session(
                    live, snapshot, identity, browser_identity,
                )
                live.last_session_renew_status = 'validating' if renewal_state == 'success' else renewal_state
                if renewal_state == 'success':
                    snapshot = candidate
                    renewed_session = True
                    # Even when expiry follows two signing retries, the renewed
                    # candidate gets a full bounded validation/re-signing budget.
                    attempt = 0
                    continue
                if renewal_state == 'network_failed':
                    state = 'network_failed'
                    break  # Retry later; transient errors are not manual expiry.
                state = renewal_state
            if state == 'session_expired' and dedicated_profile and identity and not dedicated_attempted:
                dedicated_attempted = True
                if (not store.acquire(lease_key, owner)
                        or not XianyuLive.renew_auth_recovery_lock(live.cookie_id, owner)):
                    live.last_token_refresh_status = 'session_superseded'
                    return None
                details = db_manager.get_cookie_details(live.cookie_id) or {}
                proxy = {key: details.get(key) for key in ('proxy_type', 'proxy_host', 'proxy_port', 'proxy_user', 'proxy_pass')}
                try:
                    candidate = await renew_from_dedicated_browser(live, identity, dedicated_profile, proxy)
                except Exception as exc:
                    logger.info('【{}】专用浏览器未能在后台恢复会话（{}）', live.cookie_id, type(exc).__name__)
                    candidate = None
                if candidate and candidate['identity'] == identity:
                    snapshot = candidate['snapshot']
                    browser_identity = candidate['browser_identity']
                    renewed_session = renewed_via_browser = True
                    live.last_session_renew_status = 'validating'
                    attempt = 0
                    continue
            if state in {'session_expired', 'verification_required'}:
                if renewed_session:
                    live.last_session_renew_status = 'validation_failed'
                live._unified_auth_retry_at = float('inf')
                live.last_token_refresh_status = 'verification_pending_manual'
                live.last_session_keepalive_status = 'verification_pending_manual'
                if state == 'session_expired':
                    live.last_token_refresh_error_message = '登录已失效，请从账号管理页重新登录'
                    action = ('专用浏览器后台续登未通过，请从账号管理页扫码登录'
                              if dedicated_attempted else '等待日常浏览器授权同步')
                    notification_message = (
                        '⚠️ 闲鱼账号链路失效\n\n'
                        f'账号: {live.cookie_id}\n'
                        f'故障链路: {"会话保活" if keepalive else "Token 刷新"}\n'
                        '结果: 失败\n'
                        '原因: 闲鱼返回 Session 过期，当前 Cookie/登录会话已失效\n'
                        f'自动处理: {action}\n'
                        '当前状态: 消息服务等待认证恢复\n'
                        f'故障时间: {time.strftime("%Y-%m-%d %H:%M:%S")}'
                    )
                else:
                    live.last_token_refresh_error_message = '平台要求验证，请从账号管理页完成验证'
                    notification_message = (
                        '⚠️ 闲鱼账号链路失效\n\n'
                        f'账号: {live.cookie_id}\n'
                        f'故障链路: {"会话保活" if keepalive else "Token 刷新"}\n'
                        '结果: 需要人工验证\n'
                        '原因: 闲鱼要求完成人工身份验证，后台无法继续自动续期\n'
                        '自动处理: 已暂停后台重试，请在账号管理页完成验证\n'
                        '当前状态: 消息服务等待认证恢复\n'
                        f'故障时间: {time.strftime("%Y-%m-%d %H:%M:%S")}'
                    )
                live._create_risk_log(event_type='cookie_refresh', session_id=owner,
                                      trigger_scene='session_keepalive' if keepalive else 'token_refresh',
                                      result_code=state, event_description=live.last_token_refresh_error_message,
                                      processing_status='failed')
                if not dedicated_profile:
                    try:
                        from utils.browser_cookie_sync import wake_paired_browser
                        await wake_paired_browser(db_manager, live.cookie_id)
                    except Exception:
                        logger.warning('浏览器自动恢复未能唤起 Chrome，请检查浏览器同步设置')
                await live.send_token_refresh_notification(
                    notification_message,
                    'cookie_expired',
                    title='⚠️ 闲鱼账号链路失效',
                )
                return None
            if state not in {'token_expired', 'network_failed'}:
                break
            if attempt < 2:
                await asyncio.sleep(2 ** attempt)
            attempt += 1
        live._unified_auth_retry_at = time.monotonic() + 60
        final_state = state if state != 'success' else 'invalid_token_response'
        if renewed_session:
            live.last_session_renew_status = 'network_failed' if final_state == 'network_failed' else 'validation_failed'
        safe_codes = safe_result_codes(payload)
        error_message = (
            f"{'会话保活' if keepalive else 'Token刷新'}返回未识别结果"
            f"（result={','.join(safe_codes)}）"
            if final_state in {'unknown', 'invalid_token_response'}
            else None
        )
        if keepalive:
            previous_state = getattr(live, 'last_session_keepalive_status', None)
            live.last_session_keepalive_status = final_state
            live.last_session_keepalive_error_message = error_message
        else:
            previous_state = getattr(live, 'last_token_refresh_status', None)
            live.last_token_refresh_status = final_state
            live.last_token_refresh_error_message = error_message
        if final_state in {'unknown', 'invalid_token_response'} and previous_state != final_state:
            live._create_risk_log(
                event_type='cookie_refresh',
                session_id=owner,
                trigger_scene='session_keepalive' if keepalive else 'token_refresh',
                result_code='unknown_auth_response',
                event_description=error_message,
                event_meta={'safe_result_codes': safe_codes},
                processing_status='failed',
            )
        return None
    finally:
        store.release(lease_key, owner)
        XianyuLive.release_auth_recovery_lock(live.cookie_id, owner)


async def wait_registration(ws, mid, timeout=15):
    """Match the registration response, retaining early pushes for the consumer."""
    buffered = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        raw = await asyncio.wait_for(ws.recv(), timeout=max(.01, deadline - time.monotonic()))
        try:
            message = json.loads(raw)
        except (TypeError, ValueError):
            buffered.append(raw)
            continue
        if isinstance(message, dict) and str((message.get('headers') or {}).get('mid', '')) == str(mid) and 'code' in message:
            if str(message['code']) != '200':
                raise RuntimeError('消息服务拒绝登录凭证')
            return buffered
        buffered.append(raw)
        if len(buffered) > 256:
            raise RuntimeError('消息注册确认前收到过多未匹配响应')
    raise TimeoutError('消息注册确认超时')


async def incoming_messages(ws, buffered):
    while buffered:
        yield buffered.pop(0)
    async for message in ws:
        yield message
