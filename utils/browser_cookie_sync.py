"""Account-scoped local browser Cookie sync; no secondary browser login."""
import hashlib
import json
import re
import secrets
import time
import asyncio
import sys

import aiohttp
from fastapi import Depends, HTTPException, Request
from utils.auth_state import CookieSnapshot, classify, safe_result_codes, token_from


def parse_cookies(records):
    if not isinstance(records, list) or not 1 <= len(records) <= 300:
        raise ValueError('Cookie 数量无效')
    clean = []
    for item in records:
        domain = str(item.get('domain', '')).lower()
        host = domain.lstrip('.')
        if host != 'goofish.com' and not host.endswith('.goofish.com'):
            raise ValueError('只接受闲鱼域名的 Cookie')
        name, value = item.get('name', ''), item.get('value', '')
        if not isinstance(name, str) or not re.fullmatch(r'[!#$%&\'*+.^_`|~0-9A-Za-z-]+', name):
            raise ValueError('Cookie 名称无效')
        if not isinstance(value, str) or len(value) > 8192 or any(c in value for c in '\r\n;'):
            raise ValueError('Cookie 内容无效')
        path = item.get('path', '/')
        if not isinstance(path, str) or not path.startswith('/') or len(path) > 2048:
            raise ValueError('Cookie 路径无效')
        if item.get('partitionKey'):
            raise ValueError('暂不支持分区 Cookie')
        clean.append(dict(name=name, value=value, domain=host if item.get('hostOnly') else domain,
                          path=path, secure=bool(item.get('secure')), httpOnly=bool(item.get('httpOnly')),
                          expires=float(item.get('expirationDate', -1))))
    snapshot = CookieSnapshot(clean)
    if not snapshot.values().get('unb'):
        raise ValueError('浏览器中没有闲鱼登录身份，请先在日常浏览器登录闲鱼')
    return snapshot


async def validate_candidate(job, snapshot, metadata, proxy):
    from utils.xianyu_utils import generate_sign, generate_device_id
    url = 'https://h5api.m.goofish.com/h5/mtop.taobao.idlemessage.pc.login.token/1.0/'
    identity = snapshot.values().get('unb')
    device = metadata.get('device_id') or generate_device_id(identity)
    browser = {'user_agent': metadata['user_agent'], 'device_id': device, 'source': 'browser_extension'}
    # HTTP proxy routing follows the account settings, exactly like runtime.
    from urllib.parse import quote
    kwargs = {}
    kind = proxy.get('proxy_type')
    if kind not in (None, '', 'none'):
        if kind not in ('http', 'https'):
            raise ValueError('浏览器同步暂不支持该账号代理类型')
        credentials = ''
        if proxy.get('proxy_user'):
            credentials = quote(proxy['proxy_user'], safe='') + ':' + quote(proxy.get('proxy_pass') or '', safe='') + '@'
        kwargs['proxy'] = f"{kind}://{credentials}{proxy['proxy_host']}:{proxy['proxy_port']}"
    job.set_state('validating', '正在验证浏览器共享的登录状态')
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar(), trust_env=False) as session:
        for attempt in range(2):
            if job.cancel.is_set():
                return None
            data = json.dumps({'appKey': '444e9908a51d1cb236a27862abc769c9', 'deviceId': device}, separators=(',', ':'))
            stamp = str(int(time.time() * 1000))
            sign = snapshot.values(url).get('_m_h5_tk', '').split('_')[0]
            params = dict(jsv='2.7.2', appKey='34839810', t=stamp, v='1.0', type='originaljson', accountSite='xianyu',
                          dataType='json', api='mtop.taobao.idlemessage.pc.login.token', sessionOption='AutoLoginOnly',
                          sign=generate_sign(stamp, sign, data))
            headers = {'cookie': snapshot.header(url), 'user-agent': browser['user_agent'],
                       'origin': 'https://www.goofish.com', 'referer': 'https://www.goofish.com/'}
            async with session.post(url, params=params, data={'data': data}, headers=headers,
                                    timeout=aiohttp.ClientTimeout(total=15), **kwargs) as response:
                if response.status != 200:
                    raise ValueError('闲鱼暂时未接受会话验证，请稍后手动同步')
                payload = await response.json(content_type=None)
                snapshot.update_response(response.headers, url)
            token = token_from(payload)
            if token and snapshot.values().get('unb') == identity:
                return dict(snapshot=snapshot, identity=identity, token=token, browser_identity=browser)
            state = classify(payload)
            if state != 'token_expired':
                break
    reasons = {
        'verification_required': '闲鱼消息接口要求安全验证。请在原浏览器完成闲鱼提示的验证后再同步',
        'session_expired': '闲鱼登录会话已过期。请在原浏览器重新登录闲鱼后再同步',
        'token_expired': '闲鱼接口签名凭证刷新后仍已过期。请在原浏览器刷新闲鱼页面后再同步',
        'success': '闲鱼接口返回成功，但未取得匹配账号的消息登录凭证',
    }
    safe_codes = ','.join(safe_result_codes(payload))
    reason = reasons.get(
        state,
        f'闲鱼消息接口返回未识别的结果（result={safe_codes}），暂时无法确认失败原因',
    )
    raise ValueError(f'{reason}（{state}）；原会话未覆盖。同步不要求停留在消息页')


class SyncKeys:
    def __init__(self, db):
        self.db = db
        if getattr(db, '_sync_keys_schema_conn', None) is not db.conn:
            with db.lock:
                if getattr(db, '_sync_keys_schema_conn', None) is not db.conn:
                    db.conn.execute('CREATE TABLE IF NOT EXISTS browser_sync_keys (account_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, digest TEXT NOT NULL, expires REAL NOT NULL)')
                    columns = {r[1] for r in db.conn.execute('PRAGMA table_info(browser_sync_keys)')}
                    if 'auto_recover' not in columns:
                        db.conn.execute('ALTER TABLE browser_sync_keys ADD COLUMN auto_recover INTEGER NOT NULL DEFAULT 0')
                    db.conn.commit()
                    db._sync_keys_schema_conn = db.conn

    def issue(self, user, account):
        details = self.db.get_cookie_details(account)
        if not details or details['user_id'] != user:
            raise HTTPException(403, '无权操作该账号')
        key = secrets.token_urlsafe(32)
        with self.db.lock:
            self.db.conn.execute('''INSERT INTO browser_sync_keys (account_id,user_id,digest,expires)
                VALUES (?,?,?,?)
                ON CONFLICT(account_id) DO UPDATE SET
                    user_id=excluded.user_id,
                    digest=excluded.digest,
                    expires=excluded.expires''',
                (account, user, hashlib.sha256(key.encode()).hexdigest(), time.time() + 30 * 86400))
            self.db.conn.commit()
        return key

    def resolve(self, key):
        with self.db.lock:
            row = self.db.conn.execute('SELECT account_id,user_id FROM browser_sync_keys WHERE digest=? AND expires>?',
                                      (hashlib.sha256(key.encode()).hexdigest(), time.time())).fetchone()
        if not row:
            raise HTTPException(401, '配对码无效或已到期，请在后台重新生成')
        details = self.db.get_cookie_details(row[0])
        if not details or details['user_id'] != row[1]:
            raise HTTPException(403, '账号已移除或归属已变更')
        return row


async def wake_paired_browser(db, account):
    """Wake a closed daily Chrome only for explicitly enabled, paired accounts."""
    if sys.platform != 'darwin':
        return False
    SyncKeys(db)
    with db.lock:
        paired = db.conn.execute('SELECT 1 FROM browser_sync_keys WHERE account_id=? AND auto_recover=1 AND expires>?',
                                 (account, time.time())).fetchone()
    if not paired:
        return False
    async def run(*args):
        process = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(), timeout=10)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            return None
        return stdout.decode().strip() if process.returncode == 0 else None
    running = await run('/usr/bin/osascript', '-e', 'application "Google Chrome" is running')
    if running != 'false':
        return False
    return await run('/usr/bin/open', '-a', 'Google Chrome', 'https://www.goofish.com/im') is not None


def register_sync_routes(app, current_user):
    from utils.auth_service import get_service
    def local(request):
        if not request.client or request.client.host not in ('127.0.0.1', '::1'):
            raise HTTPException(403, '浏览器同步仅供本机访问')
    def scoped(request):
        local(request)
        token = request.headers.get('authorization', '').removeprefix('Bearer ')
        service = get_service()
        account, user = SyncKeys(service.db).resolve(token)
        return service, account, user

    @app.post('/auth/browser-sync/pair')
    async def pair(request: Request, user=Depends(current_user)):
        local(request)
        body = await request.json()
        key = SyncKeys(get_service().db).issue(user['user_id'], str(body.get('account_id', '')))
        return {'success': True, 'pairing_code': key, 'expires_days': 30}

    @app.post('/auth/browser-sync/revoke')
    async def revoke(request: Request, user=Depends(current_user)):
        local(request)
        body = await request.json()
        service = get_service()
        keys = SyncKeys(service.db)
        with service.db.lock:
            service.db.conn.execute('DELETE FROM browser_sync_keys WHERE account_id=? AND user_id=?', (str(body.get('account_id', '')), user['user_id']))
            service.db.conn.commit()
        return {'success': True}

    @app.post('/auth/browser-sync/preferences')
    async def preferences(request: Request):
        service, account, user = scoped(request)
        body = await request.json()
        enabled = body.get('auto_recover')
        if not isinstance(enabled, bool):
            raise HTTPException(400, '自动恢复设置必须为布尔值')
        target_val = int(enabled)
        with service.db.lock:
            row = service.db.conn.execute(
                'SELECT auto_recover FROM browser_sync_keys WHERE account_id=? AND user_id=?',
                (account, user),
            ).fetchone()
            if row is None or int(row[0]) != target_val:
                service.db.conn.execute('UPDATE browser_sync_keys SET auto_recover=? WHERE account_id=? AND user_id=?',
                                        (target_val, account, user))
                service.db.conn.commit()
        return {'success': True}

    @app.post('/auth/browser-sync/push')
    async def push(request: Request):
        service, account, user = scoped(request)
        raw = await request.body()
        if len(raw) > 262144:
            raise HTTPException(413, 'Cookie 数据过大')
        try:
            body = json.loads(raw)
            snapshot = parse_cookies(body.get('cookies'))
            ua = body.get('user_agent', '')
            if not isinstance(ua, str) or not ua or len(ua) > 512 or '\r' in ua or '\n' in ua:
                raise ValueError('浏览器标识无效')
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(400, 'Cookie 数据无效或未登录闲鱼')
        return await service.start(user, 'extension', account, candidate_snapshot=snapshot, browser_metadata={'user_agent': ua})

    @app.get('/auth/browser-sync/health')
    async def health(request: Request):
        service, account, user = scoped(request)
        manager = service.manager_getter()
        live = getattr(manager, 'live_instances', {}).get(account)
        active = bool(manager and getattr(manager, 'cookie_status', {}).get(account, False))
        status = getattr(live, 'last_token_refresh_status', None)
        keepalive = getattr(live, 'last_session_keepalive_status', None)
        needs_recovery = active and 'verification_pending_manual' in (status, keepalive)
        ws = getattr(live, 'ws', None)
        online = bool(live and getattr(live, 'auth_registration_confirmed', False)
                      and ws and not getattr(ws, 'closed', False) and not needs_recovery)
        dedicated_profile = (getattr(live, '_auth_browser_identity', None) or {}).get('profile_key')
        return dict(account_id=account, enabled=active, online=online,
                    needs_recovery=needs_recovery and not dedicated_profile,
                    authenticating=('account:' + account) in service.active)

    @app.get('/auth/browser-sync/status/{session_id}')
    async def status(session_id: str, request: Request):
        service, account, user = scoped(request)
        result = service.get(session_id, user)
        if result.get('status') == 'not_found':
            return result
        if result.get('account_id') != account:
            raise HTTPException(403, '无权查看此同步任务')
        return result
