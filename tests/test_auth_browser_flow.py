"""Real Chromium, fully intercepted offline pages; never contacts the platform."""
import hashlib
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import sync_playwright
from utils.auth_service import AuthJob
from utils.auth_browser import DedicatedLoginRequired, run_browser


ROOT = Path(__file__).resolve().parents[1]
EXECUTABLES = list((ROOT / '.playwright-browsers').glob('chromium-*/chrome-mac-*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'))
BROWSER = os.getenv('AUTH_TEST_BROWSER') or (str(EXECUTABLES[0]) if EXECUTABLES else '')


@unittest.skipUnless(BROWSER, 'set AUTH_TEST_BROWSER to an installed Chromium executable')
class BrowserFlowTest(unittest.TestCase):
    def run_scenario(self, *, cancelled=False, wrong_identity=False):
        navigations, launches, events = [], [], []
        job = AuthJob(1, 'account', 'qr', expected_identity='123')
        payload = {'ret': ['SUCCESS::调用成功'], 'data': {'accessToken': 'fixture-token'}}
        html = '''<html><body><iframe srcdoc="<div id='nc_1_n1z'>人工验证中</div>"></iframe>
            <script>setTimeout(() => {
                document.querySelector('iframe').remove();
                fetch('/h5/mtop.taobao.idlemessage.pc.login.token/1.0/', {
                    method:'POST', body:'data=%7B%22deviceId%22%3A%22fixture-device%22%7D'});
            }, 1600);</script></body></html>'''
        with tempfile.TemporaryDirectory() as root, sync_playwright() as actual:
            class Chromium:
                def launch_persistent_context(self, profile, **options):
                    launches.append(profile)
                    options['headless'] = True
                    context = actual.chromium.launch_persistent_context(profile, **options)
                    context.add_cookies([dict(name='unb', value='456' if wrong_identity else '123', domain='.goofish.com', path='/'),
                                         dict(name='cookie2', value='fixture', domain='.goofish.com', path='/')])
                    def route(request):
                        if 'login.token' in request.request.url:
                            request.fulfill(status=200, content_type='application/json', body=json.dumps(payload))
                        elif request.request.url == 'https://www.goofish.com/im':
                            navigations.append(request.request.url)
                            request.fulfill(status=200, content_type='text/html', body=html)
                        else:
                            request.abort()
                    context.route('**/*', route)
                    context.on('page', lambda _: events.append('new-page'))
                    return context
            class Factory:
                def __enter__(self):
                    return SimpleNamespace(chromium=Chromium())
                def __exit__(self, *_):
                    pass
            class Adapter:
                def __init__(self, **_):
                    self.executable_path = BROWSER
                    self.browser_channel = None
                def _build_browser_mtop_probe_requests(self, _):
                    return []
            original_set_state = job.set_state
            def update(state, message):
                events.append(state)
                original_set_state(state, message)
                if cancelled and state == 'verification_required':
                    job.cancel.set()
            job.set_state = update
            with patch('utils.auth_browser.sync_playwright', Factory), patch.dict('sys.modules', {
                'utils.xianyu_slider_stealth': SimpleNamespace(XianyuSliderStealth=Adapter)
            }):
                result = run_browser(job, root, {})
        return result, navigations, launches, events

    def test_verification_stays_on_one_page_and_requires_real_response(self):
        result, navigations, launches, events = self.run_scenario()
        self.assertEqual(result['token'], 'fixture-token')
        self.assertEqual(result['browser_identity']['device_id'], 'fixture-device')
        self.assertEqual(len(launches), 1)
        self.assertEqual(navigations, ['https://www.goofish.com/im'])
        self.assertNotIn('new-page', events)
        self.assertIn('verification_required', events)

    def test_cancel_during_challenge_does_not_return_candidate(self):
        result, navigations, launches, events = self.run_scenario(cancelled=True)
        self.assertIsNone(result)
        self.assertEqual(len(launches), 1)
        self.assertEqual(len(navigations), 1)

    def test_wrong_account_rejected_even_with_token(self):
        with self.assertRaisesRegex(RuntimeError, '账号不一致'):
            self.run_scenario(wrong_identity=True)

    def test_headless_renewal_reuses_existing_profile_and_closes_on_success_or_challenge(self):
        message_url = 'https://www.goofish.com/im'
        profile_key = 'saved-fixture-profile'
        login_token_path = '/mtop.taobao.idlemessage.pc.login.token/1.0/'
        with tempfile.TemporaryDirectory() as root, sync_playwright() as actual:
            profile = Path(root) / 'browser_data' / ('auth_' + hashlib.sha256(profile_key.encode()).hexdigest()[:24])
            initial = actual.chromium.launch_persistent_context(str(profile), executable_path=BROWSER, headless=True)
            initial.add_cookies([
                dict(name='unb', value='123', domain='.goofish.com', path='/', expires=time.time() + 600),
                dict(name='separate-site', value='fixture', domain='example.test', path='/', expires=time.time() + 600),
            ])
            initial.close()

            class Adapter:
                def __init__(self, **_):
                    self.executable_path = BROWSER
                    self.browser_channel = None

                def _build_browser_mtop_probe_requests(self, _):
                    return []

            for challenge in (False, True):
                with self.subTest(challenge=challenge):
                    events = []
                    job = AuthJob(1, 'account', 'background_renewal', expected_identity='123', profile_key=profile_key)

                    def route(intercept):
                        path = intercept.request.url
                        if path == message_url:
                            html = '<div id="nc_1_n1z">人工验证</div>' if challenge else (
                                '<script>fetch(' + json.dumps(login_token_path) +
                                ',{method:"POST",body:"data=%7B%22deviceId%22%3A%22fixture%22%7D"})</script>'
                            )
                            intercept.fulfill(status=200, content_type='text/html', body=html)
                        elif path.endswith(login_token_path):
                            intercept.fulfill(json={'ret': ['SUCCESS::调用成功'], 'data': {'accessToken': 'fixture-token'}})
                        else:
                            intercept.abort()

                    def launch(path, **options):
                        self.assertEqual(Path(path), profile)
                        self.assertTrue(options['headless'])
                        context = actual.chromium.launch_persistent_context(path, **options)
                        context.on('close', lambda *_: events.append('closed'))
                        context.route('**/*', route)
                        return context

                    factory = SimpleNamespace(chromium=SimpleNamespace(launch_persistent_context=launch))
                    with patch('utils.auth_browser.sync_playwright') as playwright, patch.dict('sys.modules', {
                        'utils.xianyu_slider_stealth': SimpleNamespace(XianyuSliderStealth=Adapter),
                    }):
                        playwright.return_value.__enter__.return_value = factory
                        if challenge:
                            with self.assertRaises(DedicatedLoginRequired):
                                run_browser(job, root, {})
                        else:
                            result = run_browser(job, root, {})
                            self.assertEqual(result['identity'], '123')
                            self.assertEqual(result['browser_identity']['profile_key'], profile_key)
                            self.assertEqual({record['name'] for record in result['snapshot'].records.values()}, {'unb'})
                    self.assertEqual(events, ['closed'])
                    self.assertTrue(profile.is_dir())


if __name__ == '__main__':
    unittest.main()
