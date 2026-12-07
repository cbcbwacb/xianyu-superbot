const status = document.querySelector('#status');
const account = document.querySelector('#account');
async function api(path, body) {
  const response = await fetch(path, {method: body ? 'POST' : 'GET',
    headers: {'Authorization':'Bearer '+(localStorage.getItem('auth_token') || ''),'Content-Type':'application/json'},
    ...(body ? {body:JSON.stringify(body)} : {})});
  if (response.status === 401) throw new Error('请先返回管理后台登录，再打开此页');
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail || '操作失败');
  return result;
}
api('/cookies').then(accounts => {
  for (const id of accounts) {const option = document.createElement('option'); option.value=id; option.textContent=id; account.append(option);}
  if (!accounts.length) status.textContent='请先在账号管理中添加账号';
}).catch(e => status.textContent=e.message);
document.querySelector('#pair').onclick=async()=>{
  try {const result=await api('/auth/browser-sync/pair',{account_id:account.value});
    document.querySelector('#code').value=result.pairing_code;status.textContent='配对码已生成，请复制到扩展中。';
  } catch(e) {status.textContent=e.message;}
};
document.querySelector('#copy').onclick=async()=>{
  try {await navigator.clipboard.writeText(document.querySelector('#code').value);status.textContent='配对码已复制';}
  catch {status.textContent='复制失败，请选中配对码手动复制';}
};
document.querySelector('#revoke').onclick=async()=>{
  try {await api('/auth/browser-sync/revoke',{account_id:account.value});document.querySelector('#code').value='';status.textContent='已撤销扩展同步权限';}
  catch(e){status.textContent=e.message;}
};
