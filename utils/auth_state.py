"""Authentication primitives. No browser, database singleton or network side effects."""
import os
import time
import hashlib
import re
from http.cookies import SimpleCookie
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit


def enabled():
    return os.getenv('XY_UNIFIED_AUTH', 'true').lower() not in {'0', 'false', 'off'}


def classify(payload):
    if not isinstance(payload, dict):
        return 'unknown'
    ret = payload.get('ret') or []
    ret = [ret] if isinstance(ret, str) else ret
    text = ' '.join(map(str, ret)).upper()
    if any(x in text for x in ('FAIL_SYS_USER_VALIDATE', 'RGV587', 'USER_VALIDATE')):
        return 'verification_required'
    if 'SESSION_EXPIRED' in text or 'SESSION过期' in text:
        return 'session_expired'
    # MTop returns TOKEN_EMPTY when the short-lived H5 signing pair has
    # expired or is absent.  That response also rotates _m_h5_tk and
    # _m_h5_tk_enc, so it must follow the bounded token-retry path instead
    # of being treated as an unknown terminal response.
    if any(x in text for x in ('TOKEN_EMPTY', 'TOKEN_EXPIRED', 'TOKEN_EXOIRED', '令牌过期')):
        return 'token_expired'
    if any(str(x).startswith('SUCCESS::') for x in ret):
        return 'success'
    return 'unknown'


def safe_result_codes(payload, limit=3):
    """Return response result codes without retaining messages or sensitive data."""
    if not isinstance(payload, dict):
        return ['INVALID_PAYLOAD']
    ret = payload.get('ret') or []
    ret = [ret] if isinstance(ret, str) else ret
    codes = []
    for item in ret:
        code = str(item or '').split('::', 1)[0].strip().upper()
        code = re.sub(r'[^A-Z0-9_.-]+', '_', code)[:80]
        if code and code not in codes:
            codes.append(code)
        if len(codes) >= max(1, int(limit or 1)):
            break
    return codes or ['EMPTY_RET']


def cookie_capabilities(values, *, token_present=False, registration_confirmed=False):
    """Describe auth capabilities without exposing Cookie values.

    Cookie names are evidence only. Server Token validation and message
    registration remain the authority for online/readiness decisions.
    """
    names = {str(name) for name, value in dict(values or {}).items() if value not in (None, '')}
    durable_session_names = {'cookie2', 'sgcookie', 't'}
    durable_session_names.update(name for name in names if name.startswith('havana_lgc2_'))
    device_context_names = {'cna', 'tfstk', 'isg', 'xlly_s', 'tracknick'}
    challenge_names = {name for name in names if name.lower().startswith('x5')}
    has_identity = 'unb' in names
    has_session_evidence = bool(names & durable_session_names)
    has_h5_signing = '_m_h5_tk' in names
    return {
        'identity_cookie_ready': has_identity,
        'session_cookie_evidence': has_session_evidence,
        'h5_signing_cookie_ready': has_h5_signing,
        'h5_signing_pair_ready': has_h5_signing and '_m_h5_tk_enc' in names,
        'message_token_ready': bool(token_present),
        'message_registration_ready': bool(registration_confirmed),
        'message_chain_ready': bool(has_identity and token_present and registration_confirmed),
        'delivery_http_cookie_ready': bool(
            has_identity and has_session_evidence and has_h5_signing and '_m_h5_tk_enc' in names
        ),
        'present_session_cookie_names': sorted(names & durable_session_names),
        'present_device_cookie_names': sorted(names & device_context_names),
        'present_challenge_cookie_names': sorted(challenge_names),
        'notes': {
            'server_validation_required': True,
            'h5_signing_cookie_rotates': True,
            'challenge_cookies_are_transient': True,
        },
    }


def missing_delivery_cookie_fields(values):
    """Return capability labels missing from an automatic-delivery Cookie snapshot."""
    capabilities = cookie_capabilities(values)
    missing = []
    if not capabilities['identity_cookie_ready']:
        missing.append('unb')
    if not capabilities['session_cookie_evidence']:
        missing.append('cookie2|sgcookie|t|havana_lgc2_*')
    if not capabilities['h5_signing_cookie_ready']:
        missing.append('_m_h5_tk')

    names = {
        str(name) for name, value in dict(values or {}).items()
        if value not in (None, '')
    }
    if '_m_h5_tk_enc' not in names:
        missing.append('_m_h5_tk_enc')
    return missing


def token_from(payload):
    if classify(payload) != 'success':
        return None
    data = payload.get('data') or {}
    return data.get('accessToken') if isinstance(data, dict) else None


def trusted_url(url):
    host = (urlsplit(url).hostname or '').lower()
    return host == 'goofish.com' or host.endswith('.goofish.com')


class CookieSnapshot:
    """Retain browser cookie attributes; derive headers for a specific URL."""
    def __init__(self, records=()):
        self.records = {self.key(r): dict(r) for r in records}

    @staticmethod
    def key(record):
        return (record['name'], record.get('domain', ''), record.get('path', '/'))

    @classmethod
    def from_header(cls, header):
        records = []
        for part in (header or '').split(';'):
            name, sep, value = part.strip().partition('=')
            if name and sep:
                records.append(dict(name=name, value=value, domain='.goofish.com', path='/', secure=True))
        return cls(records)

    def for_url(self, url, now=None):
        target = urlsplit(url)
        now = time.time() if now is None else now
        host, path = target.hostname or '', target.path or '/'
        result = []
        for r in self.records.values():
            domain, prefix = r.get('domain', ''), r.get('path', '/')
            matches = host == domain.lstrip('.') or (domain.startswith('.') and host.endswith(domain))
            path_matches = path == prefix or (path.startswith(prefix) and (prefix.endswith('/') or path[len(prefix):].startswith('/')))
            expiry = r.get('expires', -1)
            if matches and path_matches and (not r.get('secure') or target.scheme == 'https') and (expiry == -1 or expiry > now):
                result.append(r)
        return sorted(result, key=lambda r: len(r.get('path', '/')), reverse=True)

    def header(self, url):
        return '; '.join(f"{r['name']}={r['value']}" for r in self.for_url(url))

    def values(self, url='https://www.goofish.com/im'):
        result = {}
        for r in self.for_url(url):
            result.setdefault(r['name'], r['value'])
        return result

    def update_response(self, headers, url):
        host = urlsplit(url).hostname or ''
        path = urlsplit(url).path or '/'
        default_path = path.rsplit('/', 1)[0] or '/'
        if hasattr(headers, 'getall'):
            values = headers.getall('Set-Cookie', [])
        elif hasattr(headers, 'get_all'):
            values = headers.get_all('Set-Cookie') or []
        else:
            values = headers.get('Set-Cookie', headers.get('set-cookie', []))
            if isinstance(values, str):
                values = [values]
        for value in values:
            jar = SimpleCookie()
            try:
                jar.load(value)
            except Exception:
                continue
            for name, m in jar.items():
                domain = m['domain'].lower() or host
                if m['domain']:
                    domain = '.' + domain.lstrip('.')
                if host != domain.lstrip('.') and not host.endswith(domain):
                    continue
                expiry = -1
                try:
                    if m['max-age']:
                        expiry = time.time() + int(m['max-age'])
                    elif m['expires']:
                        expiry = parsedate_to_datetime(m['expires']).timestamp()
                except (ValueError, TypeError, OverflowError):
                    continue
                record = dict(name=name, value=m.value, domain=domain,
                              path=m['path'] or default_path, expires=expiry,
                              secure=bool(m['secure']), httpOnly=bool(m['httponly']))
                if m['samesite'].capitalize() in {'Lax', 'Strict', 'None'}:
                    record['sameSite'] = m['samesite'].capitalize()
                key = self.key(record)
                if expiry != -1 and expiry <= time.time():
                    self.records.pop(key, None)
                else:
                    self.records[key] = record


class StaleSession(RuntimeError):
    pass


class SessionStore:
    """Atomic encrypted cookie snapshots in the existing application database."""
    def __init__(self, db):
        self.db = db
        if getattr(db, '_auth_schema_conn', None) is not db.conn:
            with db.lock:
                if getattr(db, '_auth_schema_conn', None) is not db.conn:
                    db.conn.execute('''CREATE TABLE IF NOT EXISTS auth_snapshots (
                        account_id TEXT PRIMARY KEY, version INTEGER NOT NULL,
                        records TEXT NOT NULL, identity TEXT NOT NULL, verified_at REAL NOT NULL,
                        browser_identity TEXT NOT NULL DEFAULT '{}',header_hash TEXT NOT NULL DEFAULT '')''')
                    columns = {r[1] for r in db.conn.execute('PRAGMA table_info(auth_snapshots)')}
                    if 'header_hash' not in columns:
                        db.conn.execute("ALTER TABLE auth_snapshots ADD COLUMN header_hash TEXT NOT NULL DEFAULT ''")
                    db.conn.execute('''CREATE TABLE IF NOT EXISTS auth_leases (
                        account_id TEXT PRIMARY KEY, owner TEXT NOT NULL, expires REAL NOT NULL)''')
                    db.conn.execute('CREATE UNIQUE INDEX IF NOT EXISTS auth_snapshot_identity ON auth_snapshots(identity)')
                    db.conn.execute('''CREATE TABLE IF NOT EXISTS auth_attempts (
                        id TEXT PRIMARY KEY,user_id INTEGER NOT NULL,account_id TEXT NOT NULL,
                        state TEXT NOT NULL,message TEXT NOT NULL,updated REAL NOT NULL,cookie_saved INTEGER NOT NULL)''')
                    db.conn.commit()
                    db._auth_schema_conn = db.conn
                    db._auth_read_cache = {}

    def _get_read_cache(self):
        cache = getattr(self.db, '_auth_read_cache', None)
        if cache is None:
            cache = {}
            self.db._auth_read_cache = cache
        return cache

    def find_account_id_by_identity(self, identity: str):
        """O(1) indexed lookup in auth_snapshots(identity) to avoid full-table Fernet decryption."""
        with self.db.lock:
            row = self.db.conn.execute(
                'SELECT account_id FROM auth_snapshots WHERE identity=?',
                (str(identity),),
            ).fetchone()
        return row[0] if row else None

    def acquire(self, key, owner, ttl=90):
        with self.db.lock:
            cursor = self.db.conn.execute('''INSERT INTO auth_leases VALUES (?,?,?)
                ON CONFLICT(account_id) DO UPDATE SET owner=excluded.owner,expires=excluded.expires
                WHERE auth_leases.expires < ? OR auth_leases.owner=excluded.owner''',
                (key, owner, time.time() + ttl, time.time()))
            self.db.conn.commit()
            return cursor.rowcount == 1

    def release(self, key, owner):
        with self.db.lock:
            self.db.conn.execute('DELETE FROM auth_leases WHERE account_id=? AND owner=?', (key, owner))
            self.db.conn.commit()

    def read(self, account_id):
        import json
        with self.db.lock:
            row = self.db.conn.execute('SELECT version, records, identity, browser_identity,header_hash FROM auth_snapshots WHERE account_id=?', (account_id,)).fetchone()
            cookie = self.db.conn.execute('SELECT value FROM cookies WHERE id=?', (account_id,)).fetchone()
        if not row:
            self._get_read_cache().pop(account_id, None)
            return 0, None, None, {}
        if not cookie:
            self._get_read_cache().pop(account_id, None)
            return row[0], None, None, {}
        cache = self._get_read_cache()
        cached = cache.get(account_id)
        if cached and cached[0] == row[0] and cached[1] == row[1] and cached[2] == cookie[0]:
            # Fast path: skip 2x Fernet decryption + json.loads + sha256 while returning isolated copy
            records_copy = [dict(r) for r in cached[3]]
            return row[0], CookieSnapshot(records_copy), cached[4], dict(cached[5])
        records_list = json.loads(self.db._decrypt_secret(row[1]))
        digest = hashlib.sha256(self.db._decrypt_secret(cookie[0]).encode()).hexdigest()
        if row[4] and digest != row[4]:
            # A deliberate legacy-mode change invalidates the old snapshot.
            cache.pop(account_id, None)
            return row[0], None, None, {}
        browser_identity = json.loads(row[3])
        cache[account_id] = (row[0], row[1], cookie[0], [dict(r) for r in records_list], row[2], dict(browser_identity))
        return row[0], CookieSnapshot(records_list), row[2], browser_identity

    def commit(self, account_id, user_id, snapshot, identity, expected_version,
               browser_identity=None, username=None, password=None, lease_owner=None):
        import json
        if snapshot.values().get('unb') != identity:
            raise ValueError('账号身份与 Cookie 不一致')
        db = self.db
        with db.lock:
            try:
                db.conn.execute('BEGIN IMMEDIATE')
                if lease_owner:
                    lease = db.conn.execute('SELECT owner,expires FROM auth_leases WHERE account_id=?', ('account:' + account_id,)).fetchone()
                    if not lease or lease[0] != lease_owner or lease[1] <= time.time():
                        raise StaleSession('认证任务已失去会话所有权')
                current = db.conn.execute('SELECT version FROM auth_snapshots WHERE account_id=?', (account_id,)).fetchone()
                if (current[0] if current else 0) != expected_version:
                    raise StaleSession('登录会话已经更新，已忽略旧结果')
                bound = db.conn.execute('SELECT account_id FROM auth_snapshots WHERE identity=? AND account_id<>?', (identity, account_id)).fetchone()
                if bound:
                    raise ValueError('该闲鱼账号已绑定另一个账号条目')
                row = db.conn.execute('SELECT user_id FROM cookies WHERE id=?', (account_id,)).fetchone()
                if row and row[0] != user_id:
                    raise PermissionError('该账号属于其他用户')
                header = snapshot.header('https://www.goofish.com/im')
                cookie = db._encrypt_secret(header)
                if row:
                    db.conn.execute('UPDATE cookies SET value=? WHERE id=?', (cookie, account_id))
                else:
                    db.conn.execute('INSERT INTO cookies (id,value,user_id) VALUES (?,?,?)', (account_id, cookie, user_id))
                if username is not None and password is not None:
                    db.conn.execute('UPDATE cookies SET username=?,password=? WHERE id=?', (username, db._encrypt_secret(password), account_id))
                records_list = list(snapshot.records.values())
                encrypted_records = db._encrypt_secret(json.dumps(records_list))
                browser_identity_dict = dict(browser_identity or {})
                new_version = expected_version + 1
                db.conn.execute('INSERT OR REPLACE INTO auth_snapshots VALUES (?,?,?,?,?,?,?)',
                                (account_id, new_version,
                                 encrypted_records,
                                 identity, time.time(), json.dumps(browser_identity_dict), hashlib.sha256(header.encode()).hexdigest()))
                db.conn.commit()
                self._get_read_cache()[account_id] = (
                    new_version,
                    encrypted_records,
                    cookie,
                    [dict(r) for r in records_list],
                    identity,
                    browser_identity_dict,
                )
                return new_version
            except BaseException:
                db.conn.rollback()
                self._get_read_cache().pop(account_id, None)
                raise
