const status = document.querySelector('#status');
async function render() {
  const saved = await chrome.storage.local.get(['key','auto','message']);
  document.querySelector('#auto').checked = !!saved.auto;
  status.textContent = saved.message || (saved.key ? '已配对，可以同步' : '请在账号管理的浏览器同步页面生成配对码');
}
document.querySelector('#pair').onclick = async () => {
  const key = document.querySelector('#key').value.trim();
  if (!/^[A-Za-z0-9_-]{43}$/.test(key)) {status.textContent = '配对码格式不正确'; return;}
  await chrome.storage.local.clear();
  await chrome.storage.local.set({key,auto:false,message:'配对码已保存，请点击立即同步'});
  document.querySelector('#key').value = '';
  await render();
};
document.querySelector('#sync').onclick = async () => {
  status.textContent = '正在同步…';
  const result = await chrome.runtime.sendMessage({type:'sync'});
  status.textContent = result.message;
};
document.querySelector('#auto').onchange = async e => {
  await chrome.storage.local.set({auto:e.target.checked});
  const result = await chrome.runtime.sendMessage({type:'preferences'});
  if (!result?.success) status.textContent = '设置已保存在浏览器；本机服务暂不可达，恢复连接后自动同步设置';
};
document.querySelector('#disconnect').onclick = async () => {
  await chrome.storage.local.set({auto:false});
  const result = await chrome.runtime.sendMessage({type:'preferences'});
  if (!result?.success) {status.textContent = '本机服务暂不可达，请恢复连接后再断开，或在后台撤销配对'; return;}
  await chrome.storage.local.clear(); await render();
};
chrome.storage.onChanged.addListener(render);
render();
