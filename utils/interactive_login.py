"""Single-owner, native-browser login; verification is performed by the user."""
import hashlib
import json
import os
import threading
import time
from pathlib import Path

from playwright.sync_api import sync_playwright
from loguru import logger


_locks = {}
_lock_guard = threading.Lock()


def account_lock(account_id):
    with _lock_guard:
        return _locks.setdefault(account_id, threading.Lock())


def visible(frame, selector):
    locator = frame.locator(selector).first
    return locator if locator.count() and locator.is_visible() else None


_INSPECT_FRAME_JS = """() => {
    const isVis = (sel) => {
        const el = document.querySelector(sel);
        if (!el) return false;
        const st = window.getComputedStyle(el);
        if (!st || st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
    };
    if (isVis('#nc_1_n1z, .nc_scale, .nc-container')) return 'slider_verify';
    const body = (document.body && document.body.innerText) ? document.body.innerText : '';
    if (body.includes('拍摄脸部') || body.includes('人脸验证')) return 'face_verify';
    if (isVis('input[autocomplete="one-time-code"]')) return 'sms_verify';
    if (body.includes('安全验证') || body.includes('请完成验证')) return 'identity_verify';
    if (isVis('#fm-login-id, #fm-login-password')) return 'login_page';
    return null;
}"""


def inspect_page(page):
    """Observe visible content only. Never click, navigate or create a page.

    Uses a single frame.evaluate() IPC round-trip per frame (with locator fallback for mocks).
    """
    detected = None
    for frame in page.frames:
        try:
            evaluate_fn = getattr(frame, 'evaluate', None)
            if callable(evaluate_fn):
                result = evaluate_fn(_INSPECT_FRAME_JS)
                if result in ('slider_verify', 'face_verify', 'sms_verify', 'identity_verify'):
                    return result
                if result == 'login_page':
                    detected = 'login_page'
                continue
            if visible(frame, '#nc_1_n1z, .nc_scale, .nc-container'):
                return 'slider_verify'
            body = frame.locator('body').inner_text(timeout=1000)
            if '拍摄脸部' in body or '人脸验证' in body:
                return 'face_verify'
            if visible(frame, 'input[autocomplete="one-time-code"]'):
                return 'sms_verify'
            if '安全验证' in body or '请完成验证' in body:
                return 'identity_verify'
            if visible(frame, '#fm-login-id, #fm-login-password'):
                detected = 'login_page'
        except Exception:
            continue
    return detected


def run_login(owner, account, password, callback=None):
    key = str(owner.pure_user_id)
    lock = account_lock(key)
    if not lock.acquire(blocking=False):
        owner.last_login_error = '该账号已有登录窗口，请完成或取消当前登录'
        return None
    owner.login_cancel_event = threading.Event()
    owner.last_browser_token_payload = None
    owner.last_login_error = ''
    profile = Path(owner.project_root) / 'browser_data' / ('interactive_' + hashlib.sha256(key.encode()).hexdigest()[:20])
    context = None
    try:
        profile.mkdir(parents=True, exist_ok=True)
        # Chromium itself locks the profile across processes; never fall back to
        # a second temporary profile if that lock is held.
        with sync_playwright() as playwright:
            options = dict(headless=False, no_viewport=True, locale='zh-CN')
            if owner.executable_path:
                options['executable_path'] = owner.executable_path
            elif owner.browser_channel:
                options['channel'] = owner.browser_channel
            else:
                owner._ensure_project_playwright_browser()
                if owner.executable_path:
                    options['executable_path'] = owner.executable_path
            proxy = owner.proxy_config or {}
            if proxy.get('proxy_type') not in (None, '', 'none'):
                options['proxy'] = {'server': f"{proxy['proxy_type']}://{proxy['proxy_host']}:{proxy['proxy_port']}"}
                if proxy.get('proxy_user'):
                    options['proxy'].update(username=proxy['proxy_user'], password=proxy.get('proxy_pass', ''))
            context = playwright.chromium.launch_persistent_context(str(profile), **options)
            owner.context = context
            page = context.pages[0] if context.pages else context.new_page()
            owner.page = page

            def observe_response(response):
                if 'mtop.taobao.idlemessage.pc.login.token/' not in response.url:
                    return
                try:
                    payload = response.json()
                    data = payload.get('data') or {}
                    if data.get('accessToken'):
                        owner.last_browser_token_payload = data
                except Exception:
                    pass

            context.on('response', observe_response)
            page.goto('https://www.goofish.com/im', wait_until='domcontentloaded', timeout=30000)
            deadline = time.monotonic() + 450
            submitted = False
            notified = set()
            probes = 0
            previous_fingerprint = None
            last_probe = 0
            try:
                while time.monotonic() < deadline and not owner.login_cancel_event.is_set():
                    if page.is_closed():
                        owner.last_login_error = '登录窗口已关闭'
                        return None
                    if owner.last_browser_token_payload:
                        cookies = owner._flatten_cookies_by_domain_preference(context.cookies(), ('goofish.com',))
                        if key.isdigit() and cookies.get('unb') != key:
                            owner.last_login_error = '登录账号与所选账号不一致，未保存Cookie'
                            return None
                        owner.last_browser_token_status = 'success'
                        return cookies
                    state = inspect_page(page)
                    if state == 'login_page' and not submitted:
                        for frame in page.frames:
                            try:
                                tab = visible(frame, 'a.password-login-tab-item')
                                if tab:
                                    tab.click(timeout=1500)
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
                            except Exception:
                                continue
                    elif state and state not in notified:
                        notified.add(state)
                        path = Path(owner.project_root) / 'static/uploads/images' / f'login_{hashlib.sha256(key.encode()).hexdigest()[:12]}_{int(time.time())}.png'
                        page.screenshot(path=str(path))
                        owner._notify_verification_required(state, None, str(path), callback, '账号登录')
                        logger.info('登录等待人工操作，保持当前页面: {}', state)
                    elif not state and probes < 3 and time.monotonic() - last_probe > 15:
                        cookies = owner._flatten_cookies_by_domain_preference(context.cookies(), ('goofish.com',))
                        fingerprint = hashlib.sha256(json.dumps(cookies, sort_keys=True).encode()).hexdigest()
                        requests = owner._build_browser_mtop_probe_requests(cookies)
                        if requests and fingerprint != previous_fingerprint:
                            previous_fingerprint = fingerprint
                            last_probe = time.monotonic()
                            probes += 1
                            result = owner._execute_browser_cookie_warmup_probe(context, page, requests[0], timeout_ms=8000, prefer_page_fetch=True)
                            payload = json.loads(result.get('text') or '{}')
                            data = payload.get('data') or {}
                            if data.get('accessToken'):
                                owner.last_browser_token_payload = data
                            else:
                                owner.last_login_error = '页面尚未取得有效登录Token，请在当前窗口完成登录验证'
                    page.wait_for_timeout(1000)
                owner.last_login_error = '登录已取消' if owner.login_cancel_event.is_set() else '等待登录验证超时；未保存Cookie，请手动重新发起'
                return None
            finally:
                context.close()
    except Exception as exc:
        # Exception text may contain account or challenge URL; do not log it.
        owner.last_login_error = f'登录会话异常（{type(exc).__name__}），请检查当前窗口或浏览器占用'
        return None
    finally:
        owner.context = None
        owner.page = None
        lock.release()
