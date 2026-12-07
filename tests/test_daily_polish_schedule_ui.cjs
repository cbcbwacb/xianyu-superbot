const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');

const source = fs.readFileSync(require('node:path').join(__dirname, '../static/js/app.js'), 'utf8');
const section = source.slice(source.indexOf('// ==================== 定时擦亮任务管理'));
const nodes = {
  polishScheduleAccountId: {value:'test'}, polishScheduleTaskId: {value:''},
  polishScheduleEnabled: {checked:true}, polishScheduleHour: {value:'8'},
  polishScheduleEnd: {value:'22:00'}, polishScheduleHint: {},
};
const calls = [], toasts = [];
const context = vm.createContext({console,
  apiBase:'', document:{getElementById:id=>nodes[id] || null},
  showToast:(...args)=>toasts.push(args),
  fetchJSON:async(url, options)=>{
    calls.push({url,options});
    return {success:true,task:{next_run_at:'2026-10-23 13:28:00'}};
  },
  bootstrap:{Modal:{getInstance:()=>null}},
});
vm.runInContext(section, context);
(async()=>{
  assert.equal(context.formatPolishScheduleRange({delay_minutes:8,random_delay_max:840}),'08:00–22:00');
  assert.equal(context.formatPolishScheduleRange({delay_minutes:0,random_delay_max:1439}),'00:00–23:59');
  assert.equal(context.parsePolishScheduleEnd('23:59'),1439);
  assert.ok(Number.isNaN(context.parsePolishScheduleEnd('24:00')));
  context.refreshPolishScheduleModalState();
  assert.match(nodes.polishScheduleHint.textContent,/08:00–22:00/);
  await context.savePolishSchedule();
  assert.equal(calls[0].url,'/scheduled-tasks');
  assert.deepEqual(JSON.parse(calls[0].options.body),{account_id:'test',run_hour:8,enabled:true,random_delay_max:840});
  assert.match(toasts.at(-1)[0],/2026-10-23 13:28:00/);
  nodes.polishScheduleTaskId.value='12';
  nodes.polishScheduleEnd.value='23:59';
  await context.savePolishSchedule();
  assert.equal(calls.at(-1).url,'/scheduled-tasks/12');
  assert.equal(JSON.parse(calls.at(-1).options.body).random_delay_max,959);
  const count = calls.length;
  nodes.polishScheduleEnd.value='07:00';
  await context.savePolishSchedule();
  assert.equal(calls.length,count);
  assert.equal(toasts.at(-1)[1],'warning');
  nodes.polishScheduleEnabled.checked=false;
  context.refreshPolishScheduleModalState();
  assert.match(nodes.polishScheduleHint.textContent,/不会自动执行/);
  console.log('Daily polish UI validation, new/edit saves, range and disabled feedback passed');
})().catch(error=>{console.error(error);process.exit(1)});
