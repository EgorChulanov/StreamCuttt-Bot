const clock = () => new Date().toISOString();
const interval = 8 * 3600_000;
const leaseTime = 9 * 60_000;
const key = 'studio/v1.json';
const encoder = new TextEncoder();
const hex = data => [...new Uint8Array(data)].map(n=>n.toString(16).padStart(2,'0')).join('');
class Fault extends Error {
  constructor(status, message) { super(message); this.status = status; }
}
function requireThat(test, status, message) { if (!test) throw new Fault(status, message); }
function equal(a,b) {
  if (typeof a!=='string' || typeof b!=='string' || a.length!==b.length) return false;
  let difference=0;
  for(let i=0;i<a.length;i++) difference |= a.charCodeAt(i)^b.charCodeAt(i);
  return difference===0;
}
async function mac(secret, value) {
  const bytes=typeof secret==='string'?encoder.encode(secret):secret;
  const cryptoKey=await crypto.subtle.importKey('raw',bytes,{name:'HMAC',hash:'SHA-256'},false,['sign']);
  return crypto.subtle.sign('HMAC',cryptoKey,encoder.encode(value));
}
function fresh() {
  return {channels:[],jobs:[],clips:[],lastSeen:null,next:Date.now()+interval,voiceMode:'original',focus:'general',autoEnabled:false,activeChat:false,updates:[],garbage:[]};
}
async function read(env) {
  const object=await env.BUCKET.get(key);
  const state=object?await object.json():fresh();
  if(!state.studioVersion){
    Object.assign(state,{studioVersion:2,game:'gta',focus:'secrets',sourceMode:'archive',voiceMode:'dub_male',
      mode:'trending',fontStyle:'auto',autoEnabled:false});
  }
  return {state,etag:object?.etag};
}
async function change(env, update) {
  for(let attempt=0;attempt<7;attempt++){
    const {state,etag}=await read(env);
    const value=update(state);
    const saved=await env.BUCKET.put(key,JSON.stringify(state),{onlyIf:etag?{etagMatches:etag}:{etagDoesNotMatch:'*'}});
    if(saved) return value;
    await new Promise(done=>setTimeout(done,12+Math.random()*70));
  }
  throw new Fault(409,'Кабинет обновляется. Повторите действие.');
}
const json=(data,status=200)=>Response.json(data,{status,headers:{'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'}});
async function body(req) {
  requireThat(Number(req.headers.get('Content-Length')||0)<=24000,413,'Слишком большой запрос.');
  const text=await req.text();requireThat(text.length<=24000,413,'Слишком большой запрос.');
  try {const value=JSON.parse(text); if(value && typeof value==='object')return value;}catch {}
  throw new Fault(400,'Некорректный запрос.');
}

export {clock,interval,leaseTime,encoder,hex,Fault,requireThat,equal,mac,read,change,json,body};
