"""Bridge authenticated business requests to the versioned Cookie store."""

import secrets
from typing import Optional, Tuple

from utils.auth_state import CookieSnapshot, SessionStore, StaleSession, enabled


def _resolve_live_instance(account_id: str):
    try:
        from cookie_manager import manager
        if manager:
            live = getattr(manager, 'live_instances', {}).get(str(account_id))
            if live is not None:
                return live
    except Exception:
        pass
    try:
        from XianyuAutoAsync import XianyuLive
        return XianyuLive.get_instance(str(account_id))
    except Exception:
        return None


def request_account_cookie_context(
    account_id: str,
    url: str,
    fallback_cookie: str = '',
) -> Tuple[str, Optional[int]]:
    """Return a URL-scoped snapshot for a standalone account service."""
    cleaned_account_id = str(account_id or '').strip()
    if not cleaned_account_id or not enabled():
        return str(fallback_cookie or ''), None

    from db_manager import db_manager

    version, snapshot, identity, _ = SessionStore(db_manager).read(cleaned_account_id)
    if snapshot is None or str(snapshot.values().get('unb') or '') != str(identity or ''):
        return str(fallback_cookie or ''), None
    return snapshot.header(url), version


def _headers_contain_set_cookie(headers) -> bool:
    """Fast pre-check before acquiring SQLite lease/lock for response cookies."""
    if not headers:
        return False
    if hasattr(headers, 'getall'):
        try:
            return bool(headers.getall('Set-Cookie', []))
        except Exception:
            pass
    if isinstance(headers, dict):
        return any(str(k).lower() == 'set-cookie' and v for k, v in headers.items())
    if hasattr(headers, 'items'):
        return any(str(k).lower() == 'set-cookie' and v for k, v in headers.items())
    try:
        return any(
            isinstance(item, (tuple, list)) and len(item) >= 2 and str(item[0]).lower() == 'set-cookie' and item[1]
            for item in headers
        )
    except TypeError:
        return True


def commit_account_response_cookie_context(
    account_id: str,
    headers,
    url: str,
    request_version: Optional[int],
    live=None,
) -> bool:
    """Commit Set-Cookie only if it belongs to the current account snapshot."""
    cleaned_account_id = str(account_id or '').strip()
    if not cleaned_account_id or not url or request_version is None or not enabled():
        return False
    if not _headers_contain_set_cookie(headers):
        return False

    from db_manager import db_manager

    store = SessionStore(db_manager)
    owner = 'business-response:' + secrets.token_urlsafe(12)
    lease_key = 'account:' + cleaned_account_id
    if not store.acquire(lease_key, owner):
        return False
    try:
        version, snapshot, identity, browser_identity = store.read(cleaned_account_id)
        if snapshot is None or version != request_version:
            return False
        before = list(snapshot.records.values())
        snapshot.update_response(headers, str(url))
        if before == list(snapshot.records.values()):
            return False
        if str(snapshot.values().get('unb') or '') != str(identity or ''):
            return False

        details = db_manager.get_cookie_details(cleaned_account_id) or {}
        active_live = live or _resolve_live_instance(cleaned_account_id)
        user_id = getattr(active_live, 'user_id', None) or details.get('user_id')
        if user_id is None:
            return False
        try:
            new_version = store.commit(
                cleaned_account_id,
                user_id,
                snapshot,
                identity,
                version,
                browser_identity,
                lease_owner=owner,
            )
        except StaleSession:
            return False

        if active_live is not None:
            active_live._auth_snapshot_version = new_version
            active_live._set_runtime_cookie_state(
                cookies_str=snapshot.header('https://www.goofish.com/im'),
                source='versioned_business_response',
            )
        return True
    finally:
        store.release(lease_key, owner)


def commit_account_cookie_header_context(
    account_id: str,
    cookie_header: str,
    expected_version: Optional[int],
    live=None,
) -> bool:
    """Commit a browser/runtime Cookie refresh without overwriting a newer login.

    Runtime refreshers historically persisted a flattened Cookie header directly.
    Merge that header into the current attributed snapshot and require the caller's
    snapshot version to still be current before writing anything.
    """
    cleaned_account_id = str(account_id or '').strip()
    if (
        not cleaned_account_id
        or not str(cookie_header or '').strip()
        or expected_version is None
        or not enabled()
    ):
        return False

    from db_manager import db_manager
    store = SessionStore(db_manager)
    owner = 'runtime-cookie:' + secrets.token_urlsafe(12)
    lease_key = 'account:' + cleaned_account_id
    if not store.acquire(lease_key, owner):
        return False
    try:
        version, snapshot, identity, browser_identity = store.read(cleaned_account_id)
        if snapshot is None or version != expected_version:
            return False

        incoming_values = CookieSnapshot.from_header(cookie_header).values()
        if str(incoming_values.get('unb') or '') != str(identity or ''):
            return False

        existing_names = set()
        for record in snapshot.records.values():
            name = str(record.get('name') or '')
            if name in incoming_values:
                record['value'] = incoming_values[name]
                existing_names.add(name)
        for name, value in incoming_values.items():
            if name not in existing_names:
                record = dict(
                    name=name,
                    value=value,
                    domain='.goofish.com',
                    path='/',
                    secure=True,
                )
                snapshot.records[snapshot.key(record)] = record

        details = db_manager.get_cookie_details(cleaned_account_id) or {}
        active_live = live or _resolve_live_instance(cleaned_account_id)
        user_id = getattr(active_live, 'user_id', None) or details.get('user_id')
        if user_id is None:
            return False
        try:
            new_version = store.commit(
                cleaned_account_id,
                user_id,
                snapshot,
                identity,
                version,
                browser_identity,
                lease_owner=owner,
            )
        except StaleSession:
            return False

        if active_live is not None:
            active_live._auth_snapshot_version = new_version
            active_live._set_runtime_cookie_state(
                cookies_str=snapshot.header('https://www.goofish.com/im'),
                source='versioned_runtime_refresh',
            )
        return True
    finally:
        store.release(lease_key, owner)


def request_cookie_context(live, url: str, fallback_cookie: str = '') -> Tuple[str, Optional[int]]:
    """Return the newest URL-scoped Cookie header and its snapshot version."""
    if live is None or not enabled():
        return str(fallback_cookie or getattr(live, 'cookies_str', '') or ''), None
    return request_account_cookie_context(
        live.cookie_id,
        url,
        str(fallback_cookie or getattr(live, 'cookies_str', '') or ''),
    )


async def apply_response_cookie_context(live, headers, url: str, request_version: Optional[int]) -> bool:
    """Commit response Cookies only when the request used the current session version."""
    if live is None or not enabled() or request_version is None:
        return False
    return commit_account_response_cookie_context(
        live.cookie_id,
        headers,
        url,
        request_version,
        live=live,
    )
