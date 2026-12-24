// Line-oriented CDP driver for ui_check.py. Fresh profile and loopback only.
import {spawn} from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import readline from 'node:readline';
import {setTimeout as delay} from 'node:timers/promises';
const [brave,profile,origin,out]=process.argv.slice(2);
if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('loopback only');
const proc=spawn(brave,['--headless=new','--no-first-run','--no-default-browser-check','--disable-background-networking','--disable-sync','--disable-extensions','--disable-component-update','--disable-gpu','--disable-brave-update','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','--user-data-dir='+profile,'--remote-debugging-address=127.0.0.1','--remote-debugging-port=0','about:blank'],{stdio:'ignore',windowsHide:true});
const port=path.join(profile,'DevToolsActivePort');
for(let i=0;i<150&&!fs.existsSync(port);i++)await delay(100);
await delay(100);
const [p,route]=fs.readFileSync(port,'utf8').split(/\r?\n/);
const ws=new WebSocket(`ws://127.0.0.1:${p}${route}`);
await new Promise((ok,no)=>{ws.onopen=ok;ws.onerror=no});
let n=0,sid;const wait=new Map(),errors=[];
ws.onmessage=e=>{const m=JSON.parse(e.data);
  if(m.method==='Runtime.exceptionThrown')errors.push(m.params.exceptionDetails.exception?.description??m.params.exceptionDetails.text);
  if(m.method==='Log.entryAdded'&&m.params.entry.source==='security')errors.push(m.params.entry.text);
  const w=wait.get(m.id);if(w){wait.delete(m.id);m.error?w[1](Error(m.error.message)):w[0](m.result)}};
const cmd=(method,params={},sessionId=sid)=>new Promise((ok,no)=>{wait.set(++n,[ok,no]);ws.send(JSON.stringify({id:n,method,params,sessionId}))});
const {targetId}=await cmd('Target.createTarget',{url:'about:blank'});
sid=(await cmd('Target.attachToTarget',{targetId,flatten:true})).sessionId;
for(const d of ['Page','Runtime','Log'])await cmd(d+'.enable');
const size=width=>cmd('Emulation.setDeviceMetricsOverride',{width,height:1000,deviceScaleFactor:1,mobile:false});
await size(1280);await cmd('Page.navigate',{url:origin+'/'});
const run=async expression=>{const r=await cmd('Runtime.evaluate',{expression,returnByValue:true});if(r.exceptionDetails)throw Error(r.exceptionDetails.exception?.description??r.exceptionDetails.text);return r.result.value??null};
for await(const line of readline.createInterface({input:process.stdin})){
  const m=JSON.parse(line);let reply;
  try{let value=null;
    if(m.eval)value=await run(m.eval);
    else if(m.click)value=await run(`(()=>{const b=[...document.querySelectorAll('button')].find(b=>b.textContent===${JSON.stringify(m.click)});if(!b||b.disabled)throw Error('button unavailable');b.click();return true})()`);
    else if(m.width){await size(m.width);await delay(250)}
    else if(m.shot)fs.writeFileSync(path.join(out,m.shot),Buffer.from((await cmd('Page.captureScreenshot',{format:'png'})).data,'base64'));
    else if(m.errors)value=errors;
    reply={value};
  }catch(e){reply={error:String(e.message)}}
  process.stdout.write(JSON.stringify(reply)+'\n');
}
sid=undefined;await Promise.race([cmd('Browser.close').catch(()=>{}),delay(1500)]);ws.close();
