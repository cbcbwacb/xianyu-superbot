const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const {webcrypto} = require('node:crypto');
const source = fs.readFileSync('browser-extension/background.js','utf8');
function fixture() {
 const state={key:'fixture',auto:false};
 const calls={reads:0,pushes:0,opens:0,reloads:0,health:0};
 let now=10000000, health={enabled:true,online:false,needs_recovery:false}, status='success', tabs=[];
 const event={addListener(){}};
 let tabUpdatedListener=null;
 const tabUpdated={addListener(listener){tabUpdatedListener=listener}};
 const chrome={storage:{local:{setAccessLevel(){},async get(){return {...state}},async set(v){Object.assign(state,v)},async remove(k){delete state[k]}}},
  cookies:{async getAll(q){assert.equal(q.domain,'goofish.com');calls.reads++;return [{name:'unb',value:'123',domain:'.goofish.com',path:'/'}]},onChanged:event},
  tabs:{async query(q){assert.equal(q.url,'https://www.goofish.com/*');return tabs},async reload(id){assert.equal(id,7);calls.reloads++},async create(o){assert.equal(o.url,'https://www.goofish.com/im');assert.equal(o.active,false);calls.opens++;return {id:7}},onUpdated:tabUpdated},
  runtime:{onMessage:event,onInstalled:event,onStartup:event},alarms:{async create(){},onAlarm:event}};
 const context=vm.createContext({TextEncoder,Uint8Array,crypto:webcrypto,AbortSignal,Date:{now:()=>now},navigator:{userAgent:'fixture'},chrome,
  async fetch(url,options){
   assert.ok(url.startsWith('http://127.0.0.1:8090/auth/browser-sync/')); assert.equal(options.redirect,'error');
   if(url.endsWith('/health')){calls.health++;return {ok:true,json:async()=>health}}
   if(url.endsWith('/push')){calls.pushes++;return {ok:true,json:async()=>({success:true,session_id:'auth_fixture',message:'验证中'})}}
   return {ok:true,json:async()=>({status,message:status==='success'?'已在线':'需要验证'})};
  }});
 vm.runInContext(source,context);
 return {state,calls,run:(manual=false)=>vm.runInContext(`sync(${manual})`,context),tick:(ms)=>now+=ms,
  health:(v)=>health=v,status:(v)=>status=v,tabs:(v)=>tabs=v,
  complete:(id=7)=>tabUpdatedListener(id,{status:'complete'}),
  restart:()=>vm.runInContext(source,vm.createContext({...context}))};
}
(async()=>{
 const f=fixture();
 await f.run();assert.equal(f.calls.health,0);assert.equal(f.calls.reads,0);
 await f.run(true);assert.equal(f.calls.pushes,1);assert.equal(f.state.session,'auth_fixture');
 await f.run();assert.equal(f.state.session,undefined);assert.ok(f.state.fingerprint);
 f.state.auto=true;f.tick(300001);
 await f.run();assert.equal(f.calls.pushes,1);
 f.health({enabled:true,online:true});await f.run();assert.equal(f.calls.pushes,1);
 // Expiry triggers a page visit even when the browser Cookie is unchanged.
 f.health({enabled:true,online:false,needs_recovery:true});await f.run();assert.equal(f.calls.opens,1);
 await f.run();assert.equal(f.calls.opens,1);assert.equal(f.calls.pushes,1);
 await f.complete();assert.equal(f.calls.pushes,2);assert.equal(f.state.recoveringSession,true);
 // Failed recovery does not refresh again during cooldown, but records actionable state.
 f.status('failed');await f.run();assert.match(f.state.message,/自动刷新后尚未恢复/);
 f.tick(300001);await f.run();assert.equal(f.calls.opens,1);assert.equal(f.calls.pushes,2);
 // Next bounded attempt reuses the message tab, never unrelated tabs.
 f.tick(600001);f.tabs([{id:8,url:'https://www.goofish.com/item?id=x'},{id:7,url:'https://www.goofish.com/im'}]);
 await f.run();assert.equal(f.calls.reloads,1);assert.equal(f.calls.opens,1);
 f.tick(30001);await f.run();f.status('success');await f.run();assert.match(f.state.message,/已在线/);
 f.health({enabled:true,online:true});await f.run();assert.equal(f.state.recoveryPending,false);
 assert.equal(f.state.cookies,undefined);assert.equal(f.state.user_agent,undefined);
 const g=fixture();g.state.auto=true;g.health({enabled:false,needs_recovery:true});await g.run();assert.equal(g.calls.opens,0);
 g.health({enabled:true,authenticating:true,needs_recovery:true});await g.run();assert.equal(g.calls.opens,0);
 g.state.recoveryPending=true;g.state.recoveryReadyAt=0;g.state.auto=false;await g.run();assert.equal(g.calls.pushes,0);
 const manifest=JSON.parse(fs.readFileSync('browser-extension/manifest.json'));
 assert.deepEqual(manifest.permissions,['cookies','storage','alarms']);assert.equal(manifest.content_scripts,undefined);
 assert.match(source,/PERIODIC_CHECK_MINUTES = 0\.5/);
 console.log('PASS: expiry detection, page refresh, forced resync, registration result, cooldown, tab reuse, disabled/busy guards, online no-op, scoped data');
})().catch(e=>{console.error(e);process.exitCode=1});
