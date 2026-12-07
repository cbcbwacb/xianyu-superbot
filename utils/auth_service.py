"""Unified user-initiated authentication and verified runtime handoff."""
import asyncio
import secrets
import threading
import time
import hashlib
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from utils.auth_state import CookieSnapshot, SessionStore, StaleSession


TERMINAL = {'success', 'failed', 'cancelled', 'expired'}


@dataclass
class AuthJob:
    user_id: int
    account_id: str
    mode: str
    expected_identity: str = ''
    id: str = field(default_factory=lambda: 'auth_' + secrets.token_urlsafe(24))
    state: str = 'processing'
    message: str = '登录任务已启动'
    cancel: threading.Event = field(default_factory=threading.Event)
    created: float = field(default_factory=time.monotonic)
    completed: float = 0
    qr_image: str = ''
    verification_type: str = ''
    task: object = None
    committed: bool = False
    version: int = 0
    is_new_account: bool = False
    profile_key: str = ''
    state_sink: object = None

    def set_state(self, state, message):
        if self.state in TERMINAL:
            return
        if self.state == state and self.message == message:
            return
        self.state, self.message = state, message
        if state in TERMINAL:
            self.completed = time.monotonic()
            self.qr_image = ''
        if self.state_sink:
            self.state_sink(self)

    def public(self):
        status = self.state
        if status == 'expired' and self.mode != 'qr':
            status = 'failed'
        if status in {'opening_browser', 'validating', 'connecting'}:
            status = 'processing'
        if self.mode != 'qr' and status in {'waiting', 'scanned'}:
            status = 'verification_required'
        return dict(success=True, session_id=self.id, status=status, stage=self.state,
                    message=self.message, error=self.message if self.state in {'failed', 'expired'} else None,
                    account_id=self.account_id, account_info={'account_id': self.account_id, 'online': self.state == 'success'},
                    is_new_account=self.is_new_account, cookie_saved=self.committed,
                    verification_type=self.verification_type or 'qr_verify',
                    qr_code_url=self.qr_image or None)


class AuthService:
    def __init__(self, db, manager_getter, browser_runner=None):
        self.db = db
        self.store = SessionStore(db)
        self.manager_getter = manager_getter
        if browser_runner is None:
            from utils.auth_browser import run_browser
            browser_runner = run_browser
        self.browser_runner = browser_runner
        self.jobs = {}
        self.active = {}
        self.guard = threading.RLock()
        self.closing = False

    def _record(self, job):
        from loguru import logger
        with self.db.lock:
            self.db.conn.execute('INSERT OR REPLACE INTO auth_attempts VALUES (?,?,?,?,?,?,?)',
                                 (job.id, job.user_id, job.account_id, job.state, job.message, time.time(), int(job.committed)))
            self.db.conn.commit()
        logger.info('认证任务 {}: {}', job.id, job.state)

    def _key(self, user_id, account_id):
        # Globally unique account IDs, provisional ownership for new QR logins.
        return 'account:' + account_id if account_id else f'new:{user_id}'

    def get(self, session_id, user_id):
        job = self.jobs.get(session_id)
        if not job:
            with self.db.lock:
                row = self.db.conn.execute('SELECT state,message,cookie_saved,account_id FROM auth_attempts WHERE id=? AND user_id=?', (session_id, user_id)).fetchone()
            if row:
                state, message, saved, account_id = row
                if state not in TERMINAL:
                    state, message = 'failed', '登录任务已中断，请重新发起'
                return dict(status=state, stage=state, message=message, cookie_saved=bool(saved), account_id=account_id)
        if not job or job.user_id != user_id:
            return {'status': 'not_found', 'message': '会话不存在或无权访问'}
        return job.public()

    def cancel_job(self, session_id, user_id):
        with self.guard:
            job = self.jobs.get(session_id)
            if not job or job.user_id != user_id:
                return {'success': False, 'status': 'not_found', 'message': '会话不存在或无权访问'}
            if job.state in TERMINAL:
                return job.public()
            if job.committed:
                return {'success': False, 'status': 'processing', 'message': '会话已保存，正在确认连接结果'}
            job.cancel.set()
            # Keep ownership until the worker closes the browser.
            job.message = '正在取消并关闭专用浏览器' if job.mode == 'background_renewal' else '正在取消并关闭登录窗口'
            return {'success': True, 'status': 'processing', 'message': job.message}

    async def start(self, user_id, mode='qr', account_id='', account='', password='', cookie='', candidate_snapshot=None, browser_metadata=None):
        account_id = str(account_id or '').strip()
        if self.closing:
            return {'success': False, 'message': '服务正在关闭'}
        if mode not in {'qr', 'password', 'import', 'extension', 'background_renewal'}:
            return {'success': False, 'message': '不支持的登录方式'}
        details = self.db.get_cookie_details(account_id) if account_id else None
        if details and details.get('user_id') != user_id:
            return {'success': False, 'message': '无权操作此账号'}
        snapshot = None
        expected = ''
        if details:
            expected = CookieSnapshot.from_header(details.get('value', '')).values().get('unb', '')
        if mode == 'import':
            snapshot = CookieSnapshot.from_header(cookie)
            identity = snapshot.values().get('unb')
            if not account_id or not identity:
                return {'success': False, 'message': '账号ID和含账号身份的 Cookie 不能为空'}
            if expected and expected != identity:
                return {'success': False, 'message': 'Cookie 与所选账号不一致'}
            expected = identity
        if mode == 'password' and (not account_id or not account or not password):
            return {'success': False, 'message': '账号ID、登录账号和密码不能为空'}
        if mode == 'extension':
            snapshot = candidate_snapshot
            if not details or snapshot is None or not expected or snapshot.values().get('unb') != expected:
                return {'success': False, 'message': '浏览器登录账号与配对账号不一致，未同步'}
        if mode == 'background_renewal' and not details:
            return {'success': False, 'message': '请先扫码添加账号，再测试后台续登'}
        key = self._key(user_id, account_id)
        with self.guard:
            for sid, old in list(self.jobs.items()):
                if old.completed and time.monotonic() - old.completed > 3600:
                    self.jobs.pop(sid, None)
            if key in self.active:
                active = self.active[key]
                if mode == 'background_renewal' and active.mode != mode:
                    return {'success': False, 'message': '该账号正在登录，请完成后再后台续登'}
                return active.public()
            job = AuthJob(user_id, account_id, mode, expected)
            if not self.store.acquire(key, job.id):
                return {'success': False, 'message': '该账号已有认证任务，请完成当前登录或稍后重试'}
            job.is_new_account = not bool(details)
            if account_id:
                version, _, _, metadata = self.store.read(account_id)
                job.version = version
                job.profile_key = metadata.get('profile_key', '')
            if mode == 'background_renewal' and not (job.profile_key and job.expected_identity):
                self.store.release(key, job.id)
                return {'success': False, 'message': '该账号尚未建立专用浏览器会话，请先扫码登录'}
            self.jobs[job.id] = self.active[key] = job
            job.state_sink = self._record
            self._record(job)
            job.task = asyncio.create_task(self._run(job, details or {}, snapshot, account, password, browser_metadata))
        return job.public()

    async def _run(self, job, details, snapshot, account, password, browser_metadata=None):
        from XianyuAutoAsync import XianyuLive
        keys = [self._key(job.user_id, job.account_id)]
        lease_task = None
        worker = None
        owner = 'unified:' + job.id
        acquired = False
        candidate = None
        try:
            if job.account_id:
                acquired, _ = XianyuLive.acquire_auth_recovery_lock(job.account_id, owner)
                if not acquired:
                    raise RuntimeError('该账号正在恢复认证，请稍后重试')

            async def renew():
                while True:
                    await asyncio.sleep(20)
                    if not all(self.store.acquire(key, job.id) for key in keys):
                        job.cancel.set()
                        return
                    if job.account_id and not XianyuLive.renew_auth_recovery_lock(job.account_id, owner):
                        job.cancel.set()
                        return

            lease_task = asyncio.create_task(renew())
            proxy = {k: details.get(k) for k in ('proxy_type', 'proxy_host', 'proxy_port', 'proxy_user', 'proxy_pass')}
            if job.mode == 'extension':
                from utils.browser_cookie_sync import validate_candidate
                worker = asyncio.create_task(validate_candidate(job, snapshot, browser_metadata or {}, proxy))
            else:
                worker = asyncio.create_task(asyncio.to_thread(self.browser_runner, job,
                                            Path(__file__).resolve().parents[1], proxy, snapshot, account, password))
            candidate = await asyncio.shield(worker)
            if job.cancel.is_set() or candidate is None:
                job.set_state('cancelled', '登录已取消，未保存 Cookie')
                return
            identity = str(candidate['identity'])
            if job.expected_identity and identity != job.expected_identity:
                raise ValueError('登录账号与所选账号不一致')
            if job.account_id:
                indexed_cid = self.store.find_account_id_by_identity(identity)
                if indexed_cid is not None:
                    if indexed_cid != job.account_id:
                        raise ValueError('该闲鱼账号已绑定其他账号条目，请在原条目重新登录')
                else:
                    for cid, value in self.db.get_all_cookies().items():
                        if cid != job.account_id and CookieSnapshot.from_header(value).values().get('unb') == identity:
                            raise ValueError('该闲鱼账号已绑定其他账号条目，请在原条目重新登录')
            if not job.account_id:
                # Resolve an existing alias via O(1) identity index first before legacy fallback.
                indexed_cid = self.store.find_account_id_by_identity(identity)
                if indexed_cid is not None:
                    existing = self.db.get_cookie_details(indexed_cid) or {}
                    if existing.get('user_id') != job.user_id:
                        raise PermissionError('该闲鱼账号已绑定其他用户')
                    job.account_id = indexed_cid
                else:
                    for cid, value in self.db.get_all_cookies().items():
                        if CookieSnapshot.from_header(value).values().get('unb') == identity:
                            existing = self.db.get_cookie_details(cid)
                            if existing.get('user_id') != job.user_id:
                                raise PermissionError('该闲鱼账号已绑定其他用户')
                            job.account_id = cid
                            break
                job.account_id = job.account_id or identity
                key = self._key(job.user_id, job.account_id)
                with self.guard:
                    if key in self.active and self.active[key] is not job:
                        raise RuntimeError('该账号已有认证任务，请完成原任务')
                    if not self.store.acquire(key, job.id):
                        raise RuntimeError('该账号已有认证任务，请完成原任务')
                    self.active[key] = job
                    keys.append(key)
                acquired, _ = XianyuLive.acquire_auth_recovery_lock(job.account_id, owner)
                if not acquired:
                    raise RuntimeError('该账号正在恢复认证，请稍后重试')
                job.version = self.store.read(job.account_id)[0]
            with self.guard:
                if job.cancel.is_set():
                    job.set_state('cancelled', '登录已取消，未保存 Cookie')
                    return
                browser_identity = candidate.get('browser_identity')
                if job.mode == 'extension' and job.profile_key:
                    browser_identity = {**(browser_identity or {}), 'profile_key': job.profile_key}
                job.version = self.store.commit(job.account_id, job.user_id, candidate['snapshot'],
                                                identity, job.version, browser_identity,
                                                username=account if job.mode == 'password' else None,
                                                password=password if job.mode == 'password' else None,
                                                lease_owner=job.id)
                job.committed = True
            account = password = ''
            job.set_state('connecting', '会话已保存，正在确认消息连接')
            manager = self.manager_getter()
            if not manager:
                raise RuntimeError('会话已保存，但账号服务未就绪')

            async def handoff():
                XianyuLive.clear_password_login_failure_backoff(job.account_id)
                XianyuLive.clear_init_auth_failure_state(job.account_id)
                XianyuLive.clear_qr_login_grace(job.account_id)
                self.db.set_cookie_qr_login_grace_until(job.account_id, 0)
                self.db.save_cookie_status(job.account_id, True)
                self.db.update_cookie_status_note(job.account_id, '')
                manager.cookie_status[job.account_id] = True
                XianyuLive.cache_auth_prewarmed_token(job.account_id, candidate['token'], 'unified_auth')
                value = candidate['snapshot'].header('https://www.goofish.com/im')
                await manager.replace_verified_cookie(job.account_id, value, job.user_id)
                deadline = time.monotonic() + 45
                while time.monotonic() < deadline:
                    live = manager.live_instances.get(job.account_id)
                    if live and getattr(live, 'auth_registration_confirmed', False) and live.ws and not getattr(live.ws, 'closed', False):
                        return True
                    await asyncio.sleep(0.5)
                return False

            if manager.loop is asyncio.get_running_loop():
                online = await handoff()
            else:
                future = asyncio.run_coroutine_threadsafe(handoff(), manager.loop)
                online = await asyncio.wrap_future(future)
            if not online:
                raise RuntimeError('登录会话已保存，但消息连接未确认成功，请检查连接状态后重试')
            message = '后台续登成功，专用浏览器已关闭，消息服务已在线'
            job.set_state('success', message if job.mode == 'background_renewal' else '登录成功，消息服务已在线')
            recovery_scenes = {
                'extension': 'browser_cookie_sync',
                'qr': 'qr_login',
                'password': 'password_login',
                'import': 'cookie_import',
                'background_renewal': 'auto_cookie_refresh',
            }
            recovery_labels = {
                'extension': '浏览器 Cookie 同步',
                'qr': '扫码登录',
                'password': '密码登录',
                'import': 'Cookie 导入',
                'background_renewal': '专用浏览器续登',
            }
            recovery = None
            try:
                recovery = self.db.record_auth_recovery_success(
                    job.account_id,
                    trigger_scene=recovery_scenes.get(job.mode, 'auth_recovery'),
                    recovery_session_id='unified:' + job.id,
                    event_description=f"登录会话已通过{recovery_labels.get(job.mode, '认证流程')}恢复",
                    processing_result='Token 验证与消息连接均已恢复',
                )
                if recovery:
                    from loguru import logger
                    logger.info(
                        '账号 {} 认证恢复已写入风控日志: failure={} recovery={}',
                        job.account_id,
                        recovery['failed_log_id'],
                        recovery['recovery_log_id'],
                    )
            except Exception as exc:
                # 风控审计写入失败不能反向破坏已经验证成功的登录会话。
                from loguru import logger
                logger.warning('认证恢复成功，但写入风控恢复标记失败: {}', exc)

            if recovery:
                failure_scenes = {
                    'session_keepalive': '会话保活',
                    'token_refresh': 'Token 刷新',
                    'auto_cookie_refresh': '自动 Cookie 刷新',
                }
                failure_reasons = {
                    'session_expired': 'Session 过期 / Cookie 登录会话失效',
                    'verification_required': '平台要求人工身份验证',
                    'unknown_auth_response': '认证接口返回未识别结果',
                    'token_expired': 'Token 过期',
                }
                recovered_message = (
                    '✅ 闲鱼账号链路已恢复\n\n'
                    f'账号: {job.account_id}\n'
                    f'此前故障: {failure_scenes.get(recovery.get("failed_trigger_scene"), "认证链路")}失败\n'
                    f'故障原因: {failure_reasons.get(recovery.get("failed_result_code"), recovery.get("failed_result_code") or "未知")}\n'
                    f'恢复方式: {recovery_labels.get(job.mode, "认证流程")}\n'
                    '验证结果: Cookie 有效，Token 验证通过，消息连接已恢复\n'
                    f'恢复时间: {time.strftime("%Y-%m-%d %H:%M:%S")}'
                )
                try:
                    from utils.notification_dispatcher import dispatch_account_notifications
                    sent = await dispatch_account_notifications(
                        job.account_id,
                        recovered_message,
                        title='✅ 闲鱼账号链路已恢复',
                        notification_type='cookie_recovered',
                    )
                    if not sent:
                        from loguru import logger
                        logger.warning('账号 {} 认证已恢复，但恢复通知未发送成功', job.account_id)
                except Exception as exc:
                    from loguru import logger
                    logger.warning('账号 {} 认证已恢复，但发送恢复通知失败: {}', job.account_id, exc)
        except asyncio.CancelledError:
            job.cancel.set()
            if worker:
                try:
                    await asyncio.shield(worker)
                except Exception:
                    pass
            job.set_state('cancelled', '服务关闭，登录任务已结束')
            raise
        except TimeoutError:
            job.set_state('expired', '等待验证超时，未保存新的 Cookie')
        except (RuntimeError, PermissionError, ValueError) as exc:
            job.set_state('failed', str(exc))
        except Exception as exc:
            job.set_state('failed', f'登录流程异常（{type(exc).__name__}），请检查浏览器或服务状态')
        finally:
            if candidate and not job.committed:
                profile_key = candidate.get('browser_identity', {}).get('profile_key', '')
                if profile_key in {'candidate:' + job.id, 'pending:' + job.id}:
                    path = Path(__file__).resolve().parents[1] / 'browser_data' / ('auth_' + hashlib.sha256(profile_key.encode()).hexdigest()[:24])
                    shutil.rmtree(path, ignore_errors=True)
            if lease_task:
                lease_task.cancel()
                await asyncio.gather(lease_task, return_exceptions=True)
            if acquired:
                XianyuLive.release_auth_recovery_lock(job.account_id, owner)
            with self.guard:
                for key in keys:
                    self.store.release(key, job.id)
                    if self.active.get(key) is job:
                        self.active.pop(key, None)

    async def shutdown(self):
        self.closing = True
        pending = [j for j in self.jobs.values() if j.task and not j.task.done()]
        for job in pending:
            job.cancel.set()
        if pending:
            await asyncio.gather(*(j.task for j in pending), return_exceptions=True)


_service = None


def get_service():
    global _service
    if _service is None:
        from db_manager import db_manager
        import cookie_manager
        _service = AuthService(db_manager, lambda: cookie_manager.manager)
    return _service
