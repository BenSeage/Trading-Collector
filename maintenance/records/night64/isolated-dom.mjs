// Integration test, fresh isolated local profile and loopback fixture only.
import {spawn} from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import {setTimeout as delay} from 'node:timers/promises';
const flags=process.argv.slice(2),url=flags.pop();
if(!/^http:\/\/127\.0\.0\.1:\d+\/#history$/.test(url))throw Error('loopback fixture only');
const dir=flags.find(x=>x.startsWith('--user-data-dir=')).split('=')[1];
const record=path.dirname(dir);
if(!path.basename(dir).startsWith('offline-web-')||fs.existsSync(path.join(dir,'DevToolsActivePort')))throw Error('fresh profile required');
const proc=spawn(flags.shift(),[...flags,'--remote-debugging-address=127.0.0.1','--remote-debugging-port=0','about:blank'],{stdio:'ignore',windowsHide:true});
let ws,sid,n=0;
const pending=new Map(),errors=[];
const cmd=(method,params={},sessionId=sid)=>new Promise((resolve,reject)=>{
  const id=++n;
  pending.set(id,{resolve,reject});
  ws.send(JSON.stringify({method,id,params,sessionId}));
});
async function dom(expression) {
 const result=await cmd('Runtime.evaluate',{expression,returnByValue:true});
 if(result.exceptionDetails)throw Error(result.exceptionDetails.text);
 return result.result.value;
}
try{
 const f=path.join(dir,'DevToolsActivePort');
 for(let i=0;i<100&&!fs.existsSync(f);++i)await delay(120);
 const [port,route]=fs.readFileSync(f,'utf8').split(/\r?\n/);
 ws=new WebSocket('ws://127.0.0.1:'+port+route);
 await new Promise((res,rej)=>{ws.onopen=res;ws.onerror=rej});
 ws.onmessage=e=>{
   const a=JSON.parse(e.data);
   if(a.method==='Runtime.exceptionThrown')errors.push(a.params.exceptionDetails.text);
   if(!a.id)return;
   const p=pending.get(a.id);pending.delete(a.id);
   if(a.error)p.reject(Error(a.error.message));else p.resolve(a.result);
 };
 const version=await cmd('Browser.getVersion');
 const {targetId}=await cmd('Target.createTarget',{url:'about:blank'});
 sid=(await cmd('Target.attachToTarget',{targetId,flatten:true})).sessionId;
 await cmd('Page.enable');await cmd('Runtime.enable');
 await cmd('Emulation.setDeviceMetricsOverride',{width:1680,height:1000,deviceScaleFactor:1,mobile:false});
 await cmd('Page.navigate',{url});
 for(let i=0;i<90;++i){
   await delay(180);
   if(await dom('document.querySelectorAll(".night-proof").length>=4'))break;
 }
 const cards=await dom('Array.from(document.querySelectorAll(".night-proof"),e=>e.outerHTML).join("\\n")');
 const rows=await dom('Array.from(document.querySelectorAll("tr:has(.night-proof)"),e=>e.innerText)');
 console.error(JSON.stringify({version:version.product,rows,errors}).slice(0,900));
 if(errors.length||rows.length!==2||!cards){
  console.error(await dom('document.body.innerText.slice(0,400)'));
  throw Error('render failed');
 }
 await dom('document.querySelector("tr:has(.night-proof)").scrollIntoView({block:"center",inline:"center"})');
 await delay(300);
 fs.writeFileSync(path.join(record,'history.png'),Buffer.from((await cmd('Page.captureScreenshot',{format:'png'})).data,'base64'));
 fs.writeFileSync(path.join(record,'screen-rows.json'),JSON.stringify({rows,errors,version:version.product},null,2));
 process.stdout.write(cards);
} finally{
 if(ws?.readyState===1){
  sid=undefined;
  await Promise.race([cmd('Browser.close'),delay(1500)]);
  ws.close();
 }
}
