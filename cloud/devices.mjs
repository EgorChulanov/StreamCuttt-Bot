import {body,json,equal,hex,mac,change,read,requireThat} from './shared.mjs';
async function deviceHash(env,value) {
  return hex(await mac(env.WORKER_KEY,'device:v1:'+value));
}
export async function issuePair(env) {
  const code=Array.from(crypto.getRandomValues(new Uint8Array(12)),n=>'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'[n%32]).join('');
  const hash=await deviceHash(env,code);
  await change(env,s=>{s.pair={hash,until:Date.now()+600_000};});
  return code;
}
export async function exchangePair(req,env) {
  const d=await body(req);
  const code=String(d.code||'').toUpperCase().replace(/[\s-]/g,'');
  requireThat(/^[A-Z2-9]{12}$/.test(code),400,'Проверьте код подключения.');
  const hash=await deviceHash(env,code);
  const token=crypto.randomUUID()+crypto.randomUUID(), entry={id:crypto.randomUUID(),label:String(d.label||'Mac').slice(0,45),hash:await deviceHash(env,token)};
  await change(env,s=>{
    requireThat(s.pair && s.pair.until>Date.now() && equal(s.pair.hash,hash),403,'Код уже использован или истёк.');
    s.devices ||= [];requireThat(s.devices.length<12,409,'Сначала отключите один из компьютеров.');
    s.devices.push(entry);delete s.pair;
  });
  return json({workerKey:token});
}
export async function checkWorker(req,env) {
  const header=req.headers.get('Authorization')||'';
  if(equal(header,'Bearer '+env.WORKER_KEY))return {id:'primary',relay:true};
  requireThat(header.startsWith('Bearer ') && header.length===79,403,'Нет доступа.');
  const hash=await deviceHash(env,header.slice(7));
  const device=(await read(env)).state.devices?.find(d=>equal(d.hash,hash));
  requireThat(device,403,'Доступ компьютера отозван.');
  return {id:device.id,relay:device.relay===true};
}
