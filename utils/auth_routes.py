"""Compatibility adapters for existing login UI and unified session API."""
from utils.auth_service import get_service


async def start_password(request, user):
    service = get_service()
    account_id = str(request.get('account_id') or '').strip()
    account, password = request.get('account', ''), request.get('password', '')
    if request.get('refresh_mode'):
        details = service.db.get_cookie_details(account_id)
        if not details or details.get('user_id') != user['user_id']:
            return {'success': False, 'message': '账号不存在或无权访问'}
        account, password = details.get('username'), details.get('password')
        # Missing credentials uses the same official-page QR flow.
        if not account or not password:
            return await service.start(user['user_id'], 'qr', account_id)
    return await service.start(user['user_id'], 'password', account_id, account=account, password=password)


async def start_qr(user):
    return await get_service().start(user['user_id'], 'qr')


async def start_import(account_id, cookie, user):
    return await get_service().start(user['user_id'], 'import', account_id, cookie=cookie)


def register_routes(app, get_current_user):
    from fastapi import Depends
    from utils.browser_cookie_sync import register_sync_routes
    register_sync_routes(app, get_current_user)

    @app.get('/auth/sessions/{session_id}')
    async def status(session_id: str, user=Depends(get_current_user)):
        return get_service().get(session_id, user['user_id'])

    @app.post('/auth/sessions/{session_id}/cancel')
    async def cancel(session_id: str, user=Depends(get_current_user)):
        return get_service().cancel_job(session_id, user['user_id'])

    @app.post('/auth/login')
    async def login(request: dict, user=Depends(get_current_user)):
        mode = request.get('mode', 'qr')
        if mode == 'password':
            return await start_password(request, user)
        if mode == 'import':
            return await start_import(request.get('account_id'), request.get('cookie'), user)
        if mode == 'background_renewal':
            return await get_service().start(user['user_id'], mode, request.get('account_id'))
        return await get_service().start(user['user_id'], 'qr', request.get('account_id', ''))

    @app.on_event('shutdown')
    async def shutdown_auth():
        from utils import auth_service
        if auth_service._service:
            await auth_service._service.shutdown()
