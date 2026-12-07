const BASE = 'http://127.0.0.1:8090';
let syncing = false;
const RECOVERY_COOLDOWN = 15 * 60 * 1000;
const RECOVERY_URL = 'https://www.goofish.com/im';
const RECOVERY_FALLBACK_DELAY = 30 * 1000;
const PERIODIC_CHECK_MINUTES = 0.5;
let lastPublishedPrefKey = null;
let lastPublishedPrefAuto = null;
chrome.storage.local.setAccessLevel({accessLevel: 'TRUSTED_CONTEXTS'});

async function publishPreferences(force = false) {
  const config = await chrome.storage.local.get(['key', 'auto']);
  if (!config.key) return;
  const autoVal = !!config.auto;
  if (!force && lastPublishedPrefKey === config.key && lastPublishedPrefAuto === autoVal) return;
  await api('/auth/browser-sync/preferences', config.key, {auto_recover: autoVal});
  lastPublishedPrefKey = config.key;
  lastPublishedPrefAuto = autoVal;
}

async function openRecoveryPage() {
  // Persist before opening: worker suspension must not create repeated tabs.
  const now = Date.now();
  await chrome.storage.local.set({recoveryAt: now, recoveryPending: true, recoveryReadyAt: now + RECOVERY_FALLBACK_DELAY,
    message: '登录已失效，正在原浏览器打开闲鱼刷新，随后自动同步'});
  const tabs = await chrome.tabs.query({url: 'https://www.goofish.com/*'});
  const existing = tabs.find(tab => tab.url === RECOVERY_URL || tab.url?.startsWith(RECOVERY_URL + '?'));
  if (existing) {
    await chrome.storage.local.set({recoveryTabId: existing.id});
    await chrome.tabs.reload(existing.id);
  } else {
    const created = await chrome.tabs.create({url: RECOVERY_URL, active: false});
    await chrome.storage.local.set({recoveryTabId: created.id});
  }
  await chrome.alarms.create('recovery-sync', {delayInMinutes: 0.5});
}
async function api(path, key, body) {
  const response = await fetch(BASE + path, {
    method: body ? 'POST' : 'GET', redirect: 'error',
    headers: {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'},
    ...(body ? {body: JSON.stringify(body)} : {}), signal: AbortSignal.timeout(20000)
  });
  if (!response.ok) throw new Error(response.status === 401 ? '配对已失效，请重新配对' : '本地服务拒绝同步，请检查后台');
  return response.json();
}
async function sync(manual = false) {
  if (syncing) return {message: '已有同步正在进行'};
  syncing = true;
  try {
    const config = await chrome.storage.local.get(['key', 'auto', 'fingerprint', 'attemptAt', 'session', 'pendingFingerprint', 'attemptFingerprint', 'recoveryAt', 'recoveryPending', 'recoveryReadyAt', 'recoveringSession']);
    if (!config.key) return {message: '请先配对'};
    await publishPreferences();
    if (config.session) {
      const state = await api('/auth/browser-sync/status/' + encodeURIComponent(config.session), config.key);
      if (!['success', 'failed', 'cancelled', 'expired', 'not_found'].includes(state.status)) {
        await chrome.alarms.create('sync-status', {delayInMinutes: 0.5});
        return {message: state.message};
      }
      await chrome.storage.local.remove('session');
      await chrome.storage.local.set({recoveringSession: false,
        message: config.recoveringSession && state.status !== 'success'
          ? '自动刷新后尚未恢复，请在已打开的闲鱼页面检查登录或验证。' + state.message : state.message,
        ...(state.status === 'success' ? {fingerprint: config.pendingFingerprint, recoveryPending: false} : {})});
      if (!manual) return {message: state.message};
    }
    let recoveryAttempt = false;
    if (!manual) {
      if (!config.auto) return {message: '自动同步已关闭'};
      const health = await api('/auth/browser-sync/health', config.key);
      if (!health.enabled || health.authenticating) return {message: '账号未启用或正在认证'};
      if (health.online) {
        await chrome.storage.local.set({recoveryPending: false, message: '消息服务在线，自动恢复监测中'});
        return {message: '消息服务在线，无需重复同步'};
      }
      if (config.recoveryPending) {
        if (Date.now() < config.recoveryReadyAt) return {message: '等待闲鱼页面刷新'};
        recoveryAttempt = true;
        await chrome.storage.local.set({recoveryPending: false});
      } else if (health.needs_recovery && Date.now() - (config.recoveryAt || 0) >= RECOVERY_COOLDOWN) {
        await openRecoveryPage();
        return {message: '正在原浏览器刷新闲鱼登录状态'};
      }
      if (!recoveryAttempt && Date.now() - (config.attemptAt || 0) < 300000) return {message: '等待下次同步'};
    }
    const cookies = (await chrome.cookies.getAll({domain: 'goofish.com'})).filter(c => !c.partitionKey);
    if (!cookies.some(c => c.name === 'unb' && c.value)) throw new Error('请先在这个浏览器登录闲鱼');
    cookies.sort((a,b) => (a.domain + a.path + a.name).localeCompare(b.domain + b.path + b.name));
    const bytes = new TextEncoder().encode(JSON.stringify(cookies));
    const fingerprint = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)), b => b.toString(16).padStart(2,'0')).join('');
    if (!manual && !recoveryAttempt && (fingerprint === config.fingerprint || fingerprint === config.attemptFingerprint)) return {message: 'Cookie 未变化'};
    await chrome.storage.local.set({attemptAt: Date.now(), attemptFingerprint: fingerprint});
    const result = await api('/auth/browser-sync/push', config.key, {cookies, user_agent: navigator.userAgent});
    if (!result.success) throw new Error(result.message);
    if ((await chrome.storage.local.get('key')).key !== config.key) return {message: '配对已改变，请重新同步'};
    await chrome.storage.local.set({session: result.session_id, pendingFingerprint: fingerprint, message: result.message, recoveringSession: recoveryAttempt});
    await chrome.alarms.create('sync-status', {delayInMinutes: 0.5});
    return {message: result.message};
  } catch (error) {
    const message = error instanceof TypeError ? '无法连接本机服务，请确认服务已启动' : error.message;
    await chrome.storage.local.set({message});
    return {message};
  } finally { syncing = false; }
}
chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (sender.id !== chrome.runtime.id) return false;
  if (message.type === 'sync') {sync(true).then(reply); return true;}
  if (message.type === 'preferences') {
    publishPreferences(true).then(() => reply({success:true})).catch(() => reply({success:false}));
    return true;
  }
});
chrome.cookies.onChanged.addListener(({cookie}) => {
  const host = cookie.domain.replace(/^\./, '');
  if (host === 'goofish.com' || host.endsWith('.goofish.com')) chrome.alarms.create('cookie-change', {delayInMinutes: 1});
});
chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
  if (changeInfo.status !== 'complete') return;
  return chrome.storage.local.get(['recoveryPending', 'recoveryTabId']).then(config => {
    if (!config.recoveryPending || config.recoveryTabId !== tabId) return;
    // Set-Cookie processing is complete when the refreshed message page finishes
    // loading, so synchronize immediately instead of waiting for the fallback alarm.
    return chrome.storage.local.set({recoveryReadyAt: 0}).then(() => sync(false));
  });
});
chrome.alarms.onAlarm.addListener(() => sync(false));
chrome.runtime.onInstalled.addListener(() => chrome.alarms.create('periodic', {periodInMinutes: PERIODIC_CHECK_MINUTES}));
chrome.runtime.onStartup.addListener(() => chrome.alarms.create('periodic', {periodInMinutes: PERIODIC_CHECK_MINUTES}));
// Recreate the alarm when an unpacked extension is reloaded or its worker restarts.
chrome.alarms.create('periodic', {periodInMinutes: PERIODIC_CHECK_MINUTES});
