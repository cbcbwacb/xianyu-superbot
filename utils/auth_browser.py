"""One persistent browser and one observed login flow, owned by one worker."""
import base64
import hashlib
import json
import time
import shutil
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

from playwright.sync_api import sync_playwright
from utils.auth_state import CookieSnapshot, token_from, classify, trusted_url
from utils.interactive_login import inspect_page, visible


class DedicatedLoginRequired(RuntimeError):
    """The dedicated profile needs the user's login or verification."""


def run_browser(job, root, proxy, initial_snapshot=None, account='', password=''):
    background = job.mode == 'background_renewal'
    if background and (not job.profile_key or not job.expected_identity or initial_snapshot is not None):
        raise DedicatedLoginRequired('请先扫码登录，建立账号的专用浏览器会话')
    # Reuse the existing executable/probe adapters; never invoke their slider solvers.
    from utils.xianyu_slider_stealth import XianyuSliderStealth
    adapter = XianyuSliderStealth(user_id=job.account_id or f'new-{job.user_id}',
                                 enable_learning=False, headless=background)
    adapter.proxy_config = proxy
    profile_key = ('candidate:' + job.id) if initial_snapshot is not None else (job.profile_key or job.account_id or ('pending:' + job.id))
    profile = Path(root) / 'browser_data' / ('auth_' + hashlib.sha256(profile_key.encode()).hexdigest()[:24])
    if background:
        if (not profile.is_dir() or profile.is_symlink()
                or profile.resolve().parent != Path(root).resolve() / 'browser_data'):
            raise DedicatedLoginRequired('专用浏览器会话不存在，请先扫码登录')
    else:
        profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        profile.chmod(0o700)
    token = None
    token_device_id = None
    verification_requested = False
    context = None
    candidate_ready = False
    job.set_state('opening_browser', '正在后台检查专用浏览器会话' if background else '正在打开登录窗口')
    with sync_playwright() as playwright:
        options = dict(headless=background, no_viewport=True, locale='zh-CN')
        if background:
            options['timeout'] = 15000
        if adapter.executable_path:
            options['executable_path'] = adapter.executable_path
        elif adapter.browser_channel:
            options['channel'] = adapter.browser_channel
        else:
            adapter._ensure_project_playwright_browser()
            if adapter.executable_path:
                options['executable_path'] = adapter.executable_path
        if proxy.get('proxy_type') not in (None, '', 'none'):
            options['proxy'] = {'server': f"{proxy['proxy_type']}://{proxy['proxy_host']}:{proxy['proxy_port']}"}
            if proxy.get('proxy_user'):
                options['proxy'].update(username=proxy['proxy_user'], password=proxy.get('proxy_pass', ''))
        try:
            context = playwright.chromium.launch_persistent_context(str(profile), **options)
            if job.cancel.is_set():
                return None
            pages = context.pages
            page = pages[0] if pages else context.new_page()
            for extra in pages[1:]:
                extra.close()
            # Imported candidates must be checked as their own session, not mixed
            # with a previously authenticated persistent browser.
            if initial_snapshot is not None:
                context.clear_cookies()
                records = list(initial_snapshot.records.values())
                if records:
                    context.add_cookies(records)

            def response_received(response):
                nonlocal token, token_device_id, verification_requested
                if not trusted_url(response.url):
                    return
                try:
                    if '/mtop.taobao.idlemessage.pc.login.token/' in urlsplit(response.url).path:
                        payload = response.json()
                        if background and classify(payload) == 'verification_required':
                            verification_requested = True
                        received = token_from(payload)
                        if received:
                            token = received
                            body = parse_qs(response.request.post_data or '')
                            token_device_id = json.loads(body.get('data', ['{}'])[0]).get('deviceId')
                    elif not background and '/qrcode/generate.do' in urlsplit(response.url).path:
                        data = response.json().get('content', {}).get('data', {})
                        code = data.get('codeContent')
                        if code:
                            import io
                            import qrcode
                            buf = io.BytesIO()
                            qrcode.make(code).save(buf, format='PNG')
                            job.qr_image = 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()
                    elif not background and '/qrcode/query.do' in urlsplit(response.url).path:
                        status = response.json().get('content', {}).get('data', {}).get('qrCodeStatus')
                        if status in {'SCANED', 'SCANNED'}:
                            job.set_state('scanned', '已扫码，请在手机上确认')
                except Exception:
                    # Never expose response bodies or challenge URLs in logs.
                    pass

            context.on('response', response_received)
            page.goto('https://www.goofish.com/im', wait_until='domcontentloaded', timeout=15000 if background else 30000)
            deadline = time.monotonic() + (20 if background else 450)
            submitted = False
            last_probe = 0.0
            probes = 0
            challenge = False
            while time.monotonic() < deadline and not job.cancel.is_set():
                if page.is_closed():
                    raise RuntimeError('登录窗口已关闭')
                records = context.cookies()
                if background:
                    records = [record for record in records
                               if trusted_url('https://' + record['domain'].lstrip('.'))]
                snapshot = CookieSnapshot(records)
                state = inspect_page(page) if background or not token else None
                if background and (state or verification_requested):
                    raise DedicatedLoginRequired('闲鱼需要重新登录或安全验证，请从账号管理扫码处理')
                if token:
                    identity = snapshot.values().get('unb')
                    if not identity:
                        raise RuntimeError('登录凭证缺少账号身份')
                    if job.expected_identity and identity != job.expected_identity:
                        raise RuntimeError('登录账号与所选账号不一致，未保存 Cookie')
                    user_agent = page.evaluate('navigator.userAgent')
                    job.set_state('validating', '后台会话验证通过' if background else '登录验证通过，正在保存会话')
                    candidate_ready = True
                    return dict(snapshot=snapshot, identity=identity, token=token,
                                browser_identity={'user_agent': user_agent, 'device_id': token_device_id,
                                                  'profile_key': profile_key}, profile=str(profile))
                # A challenge in another frame outranks a login form.
                if state in {'slider_verify', 'face_verify', 'sms_verify', 'identity_verify'}:
                    challenge = True
                    job.verification_type = state
                    job.set_state('verification_required', '请在当前浏览器窗口完成验证，系统会继续等待')
                elif state == 'login_page':
                    if job.mode == 'password' and not submitted and not challenge:
                        for frame in page.frames:
                            user = visible(frame, '#fm-login-id')
                            secret = visible(frame, '#fm-login-password')
                            button = visible(frame, 'button.password-login')
                            if user and secret and button:
                                user.fill(account)
                                secret.fill(password)
                                agreement = visible(frame, '#fm-agreement-checkbox')
                                if agreement and not agreement.is_checked():
                                    agreement.check()
                                submitted = True
                                button.click(timeout=3000)
                                break
                    job.set_state('waiting', '请在登录窗口扫码或完成登录')
                elif not state:
                    job.set_state('validating', '正在确认登录状态')
                    # Only probe after visible verification has gone away. Reuse
                    # the page cookie jar and limit requests for this whole job.
                    if probes < (2 if background else 3) and time.monotonic() - last_probe >= (8 if background else 15):
                        requests = adapter._build_browser_mtop_probe_requests(snapshot.values())
                        if requests:
                            probes += 1
                            last_probe = time.monotonic()
                            req = requests[0]
                            probe_device_id = json.loads(parse_qs(req['body'])['data'][0]).get('deviceId')
                            result = page.evaluate('''async ({url, body}) => {
                                const controller = new AbortController();
                                const timer = setTimeout(() => controller.abort(), 8000);
                                try { const r = await fetch(url, {method:'POST', credentials:'include',
                                    headers:{'content-type':'application/x-www-form-urlencoded'},
                                    body, signal:controller.signal}); return await r.json();
                                } catch (_) { return {}; } finally { clearTimeout(timer); }
                            }''', {'url': req['url'], 'body': req.get('body', req.get('data', ''))})
                            token = token_from(result)
                            if token:
                                token_device_id = probe_device_id
                            if classify(result) == 'verification_required':
                                if background:
                                    raise DedicatedLoginRequired('闲鱼需要安全验证，请从账号管理扫码处理')
                                # The official page is responsible for presenting
                                # verification. Do not navigate to API challenge URLs.
                                challenge = True
                                job.set_state('verification_required', '平台要求验证，请在当前窗口完成登录')
                page.wait_for_timeout(500)
            if job.cancel.is_set():
                return None
            if background:
                raise DedicatedLoginRequired('后台未能验证专用浏览器会话，请检查网络或重新扫码登录')
            raise TimeoutError('等待登录验证超时，请重新发起')
        finally:
            if context is not None:
                context.close()
            if not background and not candidate_ready and profile_key.startswith(('candidate:', 'pending:')):
                shutil.rmtree(profile, ignore_errors=True)
