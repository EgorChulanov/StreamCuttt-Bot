import {issuePair,exchangePair,checkWorker} from './devices.mjs';
import {queueEvent,sendEvents,nodulCallback,nextRelayEvent,recordRelay,retryEvent} from './events.mjs';
import {connectOutput,googleReturn,enqueuePublication,publicOutputs,processPublications} from './publishing.mjs';
import {clock,interval,leaseTime,encoder,hex,Fault,requireThat,equal,mac,read,change,json,body} from './shared.mjs';
async function checkUser(env, raw) {
  requireThat(typeof raw==='string' && raw.length>0 && raw.length<12000,401,'Откройте кабинет из Telegram.');
  const pairs=new URLSearchParams(raw), sig=pairs.get('hash');
  requireThat([...pairs.keys()].length===new Set(pairs.keys()).size,401,'Некорректные данные входа.');
  pairs.delete('hash');
  pairs.sort();
  const data=[...pairs].map(([k,v])=>k+'='+v).join('\n');
  const signedAt=Number(pairs.get('auth_date'))*1000, age=Date.now()-signedAt;
  const hash=hex(await mac(await mac('WebAppData',env.BOT_TOKEN),data));
  requireThat(equal(hash,sig) && Number.isFinite(age) && age>=-60_000 && age<=12*3600_000,401,'Срок сессии истёк. Откройте кабинет из меню бота.');
  let id; try {id=JSON.parse(pairs.get('user')).id;} catch {}
  requireThat(String(id)===env.OWNER_ID,403,'Этот кабинет доступен владельцу бота.');
}
function preferredMode(s) {
  if (!s.channels.length) return 'trending';
  return s.mode || s.jobs.find(j=>j.mode)?.mode || 'channels';
}
function preferences(s,d) {
  const choices={mode:['channels','trending'],voiceMode:['dub_male','dub_female','original'],focus:['general','secrets'],
    game:['gta','all'],fontStyle:['auto','gta','sport','neutral'],sourceMode:['archive','mixed','clips']};
  for(const [name,values] of Object.entries(choices)){
    if(d[name]===undefined)continue;
    const value=name==='voiceMode'&&d[name]==='narrated'?'dub_male':d[name];
    requireThat(values.includes(value),400,'Проверьте настройки монтажа.');
    s[name]=value;
  }
}
function start(s,mode,env) {
  const open=s.jobs.find(j=>['queued','running'].includes(j.status));
  if(open)return open;
  if(mode==='channels')requireThat(s.channels.length,400,'Добавьте канал или выберите поиск популярных моментов.');
  const job={id:crypto.randomUUID(),status:'queued',mode,fontRules:structuredClone(s.fontRules||{}),channels:mode==='channels'?structuredClone(s.channels):[],sourceMode:s.sourceMode||'archive',game:s.game||'all',fontStyle:s.fontStyle||'auto',voiceMode:s.voiceMode||'dub_male',focus:s.focus||'general',createdAt:clock(),message:'В очереди на монтаж',tries:0};
  s.jobs.unshift(job);s.jobs=s.jobs.slice(0,60);s.next=Date.now()+interval;queueEvent(env,s,job,'job.requested');return job;
}
function ensureLease(s,input) {
  const j=s.jobs.find(j=>j.id===input.id);
  requireThat(j && j.status==='running' && equal(j.lease,input.lease) && j.until>Date.now(),409,'Срок задания истёк.');
  return j;
}
function usedFootage(clips) {
  const completed = new Set(), windows = new Map();
  for (const clip of clips) {
    if (!clip.sourceUrl) continue;
    const ranges = (clip.scenes || []).map(s=>[s.source_start,s.source_end]);
    if (!['replay','archive'].includes(clip.sourceKind) || !ranges.length ||
        ranges.some(([a,b])=>!Number.isFinite(a)||!Number.isFinite(b)||a<0||b<=a)) {
      completed.add(clip.sourceUrl);
      continue;
    }
    windows.set(clip.sourceUrl,[...(windows.get(clip.sourceUrl)||[]),...ranges]);
  }
  for(const url of completed)windows.delete(url);
  return {exclude_urls:[...completed],exclude_windows:Object.fromEntries(windows)};
}
function addChannel(s,platform,input) {
  requireThat(['twitch','youtube'].includes(platform) && typeof input==='string',400,'Проверьте платформу и название.');
  const handle=input.trim().replace(/^@/,'').normalize('NFC');
  const allowed=platform==='twitch'?/^[a-zA-Z0-9_]{2,25}$/:/^[\p{L}\p{N}._\-\u00b7]{1,60}$/u;
  requireThat(allowed.test(handle),400,'Укажите имя канала.');
  const id=platform+':'+handle.toLowerCase();
  if(!s.channels.some(ch=>ch.id===id)){
    requireThat(s.channels.length<50,400,'Можно добавить до 50 каналов.');
    s.channels.push({id,platform,handle});
  }
}
const clipPath=(id,lease)=>'clips/'+id+'/'+lease+'.mp4';
async function signedMedia(env,origin,id) {
  const exp=(Math.floor(Date.now()/3600_000)+4)*3600;
  const signature=hex(await mac(env.MEDIA_KEY,id+':'+exp));
  return origin+'/api/video/'+id+'?expires='+exp+'&sig='+signature;
}
async function publicState(env,origin) {
  const {state:s}=await read(env);
  const clips=await Promise.all(s.clips.map(async item=>({
    id:item.id,title:item.title,source:item.channel,createdAt:item.createdAt,status:item.status,
    platform:item.platform,duration:item.duration,sourceUrl:item.sourceUrl,voiceMode:item.voiceMode,delivered:!!item.delivered,
    coverage:item.coverage,scenes:item.scenes,quality:item.quality,sourceKind:item.sourceKind,fontStyle:item.fontStyle,avatarUrl:item.avatarUrl,nodulReview:item.nodulReview,videoUrl:await signedMedia(env,origin,item.id)
  })));
  return {...publicOutputs(s,env),channels:s.channels,devices:(s.devices||[]).map(({id,label,relay})=>({id,label,relay:relay===true})),jobs:s.jobs.map(({id,status,createdAt,message,mode,editorialBrief,editorialApplied,sourceMode})=>({id,status,createdAt,message,mode,editorialBrief,editorialApplied,sourceMode})),clips,
    game:s.game,fontStyle:s.fontStyle,fontRules:s.fontRules||{},sourceMode:s.sourceMode,autoEnabled:s.autoEnabled===true,nodul:{editor:!!env.NODUL_EDITOR_URL,review:!!env.NODUL_REVIEW_URL,events:(s.events||[]).slice(-8).reverse().map(({jobId,event,attempts,lastAttemptAt,httpStatus,relayStatus,receivedAt,resultAt})=>({jobId,event,attempts,lastAttemptAt,httpStatus,relayStatus,receivedAt,resultAt}))},
    worker:{online:Date.now()-Date.parse(s.lastSeen)<4*60_000,lastSeen:s.lastSeen},mode:preferredMode(s),voiceMode:s.voiceMode||'original',focus:s.focus||'general',nextRunAt:s.autoEnabled?new Date(s.next).toISOString():null};
}
async function app(req,env,origin,ctx) {
  const d=await body(req);await checkUser(env,d.initData);
  let extra={};
  if(d.action==='pair')extra={pairCode:await issuePair(env)};
  else if(d.action==='connect')extra=await connectOutput(env,d,origin);
  else if(d.action!=='state')await change(env,s=>{
    switch(d.action){
    case 'add':addChannel(s,d.platform,d.handle);break;
    case 'remove':s.channels=s.channels.filter(c=>c.id!==d.id);break;
    case 'settings': preferences(s,d);break;
    case 'fontRule':{
      const game=String(d.name||'').normalize('NFKC').trim().toLowerCase();
      requireThat(/^[\p{L}\p{N}][\p{L}\p{N} .:'-]{0,47}$/u.test(game) && !['constructor','prototype'].includes(game),400,'Укажите название игры.');
      const rules=new Map(Object.entries(s.fontRules||{}));
      if(d.style==='auto')rules.delete(game);
      else{
        requireThat(['gta','sport','neutral'].includes(d.style),400,'Выберите гарнитуру.');
        requireThat(rules.has(game) || rules.size<30,409,'Сохранено 30 игр.');
        rules.set(game,d.style);
      }
      s.fontRules=Object.fromEntries(rules);break;
    }
    case 'schedule':
      requireThat(typeof d.enabled==='boolean',400,'Укажите состояние расписания.');
      preferences(s,d);
      if(d.enabled && !s.autoEnabled)s.next=Date.now()+interval;
      s.autoEnabled=d.enabled;break;
    case 'run':preferences(s,d);start(s,d.mode||preferredMode(s),env);break;
    case 'retryJob':{
      const j=s.jobs.find(j=>j.id===d.id);
      requireThat(j,404,'Задание не найдено.');
      if(j.status==='queued'||j.status==='running')break;
      requireThat(j.status==='failed' && !s.jobs.some(x=>['queued','running'].includes(x.status)),409,'Сейчас повтор недоступен.');
      Object.assign(j,{status:'queued',message:'Повтор в очереди на монтаж',tries:0,claimId:null,lease:null,until:0,assignment:null});
      if(!j.editorialBrief)retryEvent(env,s,j,'job.requested');
      break;
    }
    case 'unlinkDevice':s.devices=(s.devices||[]).filter(v=>v.id!==d.id);break;
    case 'deviceRelay':{
      const device=s.devices?.find(v=>v.id===d.id);
      requireThat(device && typeof d.enabled==='boolean',400,'Компьютер не найден.');
      device.relay=d.enabled;break;
    }
    case 'disconnect':s.destinations=(s.destinations||[]).filter(v=>v.id!==d.id);break;
    case 'publishPolicy':{
      const dest=s.destinations?.find(v=>v.id===d.id);
      requireThat(dest && typeof d.automatic==='boolean',400,'Площадка не найдена.');dest.automatic=d.automatic;break;
    }
    case 'retryBrief':{
      const j=s.jobs.find(j=>j.id===d.id);
      requireThat(j && env.NODUL_EDITOR_URL,409,'Редактор недоступен.');retryEvent(env,s,j,'job.requested');break;
    }
    case 'recheck':{
      const j=s.jobs.find(j=>j.id===d.id && j.status==='done'),c=s.clips.find(c=>c.id===d.id);
      requireThat(j && c && env.NODUL_REVIEW_URL,409,'Проверка недоступна.');
      if(!c.nodulReview)retryEvent(env,s,j,'clip.ready');break;
    }
    case 'publish':enqueuePublication(s,s.clips.find(c=>c.id===d.id),s.destinations?.find(t=>t.id===d.destination));break;
    case 'review':{
      const c=s.clips.find(c=>c.id===d.id);requireThat(c,404,'Ролик не найден.');
      requireThat(['approved','rejected'].includes(d.decision),400,'Неизвестное решение.');
      c.status=d.decision;
      if(c.status==='approved')for(const dest of s.destinations||[])if(dest.automatic)enqueuePublication(s,c,dest);break;
    }
    default:throw new Fault(400,'Неизвестное действие.');
    }
  });
  ctx.waitUntil(sendEvents(env));ctx.waitUntil(processPublications(env,origin,signedMedia));
  return json({ok:true,...extra,state:await publicState(env,origin)});
}
async function notify(env,origin,clip) {
  // Upload from private storage. Telegram does not have to fetch an expiring URL.
  const video=await env.BUCKET.get(clip.storageKey);
  if(!video)return null;
  const payload=new FormData();
  payload.append('chat_id',env.OWNER_ID);
  payload.append('caption',(clip.title+'\n'+clip.channel).slice(0,800));
  payload.append('supports_streaming','true');
  payload.append('reply_markup',JSON.stringify({inline_keyboard:[[{text:'Открыть монтажную',web_app:{url:origin+'/'}}]]}));
  payload.append('video',new Blob([await video.arrayBuffer()],{type:'video/mp4'}),'streamcut.mp4');
  const response=await fetch('https://api.telegram.org/bot'+env.BOT_TOKEN+'/sendVideo',{method:'POST',body:payload});
  const result=await response.json();
  return result.ok?result.result:null;
}
async function sendPending(env,origin) {
  const now=Date.now();
  const {state:seen}=await read(env);
  if(!seen.activeChat || !seen.clips.some(c=>!c.delivered && (!c.noticeAfter || c.noticeAfter<=now)))return;
  const c=await change(env,s=>{
    if(!s.activeChat)return null;
    const c=s.clips.find(c=>!c.delivered && (!c.noticeAfter || c.noticeAfter<=now));
    if(c){c.noticeTries=(c.noticeTries||0)+1;c.noticeAfter=now+Math.min(20,2**Math.min(c.noticeTries,4))*60_000;}
    return c;
  });
  if(!c)return;
  const message=await notify(env,origin,c);
  if(message)await change(env,s=>{const target=s.clips.find(x=>x.id===c.id);if(target)target.delivered=message.message_id;});
}
async function clearOld(env) {
  const {state}=await read(env);if(!state.garbage?.length)return;
  const items=state.garbage.slice(0,16);await env.BUCKET.delete(items);
  await change(env,s=>{s.garbage=s.garbage.filter(k=>!items.includes(k));});
}
async function worker(req,env,origin,ctx) {
  const device=await checkWorker(req,env);const d=await body(req);
  if(d.action==='relayNext'||d.action==='relayAck'){
    requireThat(device.relay,403,'Пересылка Nodul отключена на этом компьютере.');
    return d.action==='relayNext'?nextRelayEvent(env,d,device.id):recordRelay(env,d,device.id);
  }
  if(d.action==='finish'){
    const {state}=await read(env);
    const prior=state.clips.find(c=>c.id===d.id && equal(c.finishedLease,d.lease));
    if(prior)return json({ok:true});
    ensureLease(state,d);
    requireThat(await env.BUCKET.head(clipPath(d.id,d.lease)),409,'Файл монтажа ещё не получен.');
  }
  const result=await change(env,s=>{
    s.lastSeen=clock();
    if(d.action==='claim'){
      for(const old of s.jobs.filter(j=>j.status==='running' && j.until<=Date.now())){
        if(old.lease)s.garbage.push(clipPath(old.id,old.lease));
        old.status=old.tries>=3?'failed':'queued';old.message=old.tries>=3?'Истекло время выполнения':'Повтор после перерыва';
      }
      const attempt=typeof d.requestId==='string' && /^[a-f0-9-]{36}$/.test(d.requestId)?d.requestId:null;
      const previous=attempt && s.jobs.find(j=>j.status==='running' && j.claimId===attempt);
      if(previous){
        previous.until=Date.now()+leaseTime;
        return {job:previous.assignment};
      }
      if(s.autoEnabled && Date.now()>=s.next && !s.jobs.some(j=>['queued','running'].includes(j.status)))start(s,preferredMode(s),env);
      const j=s.jobs.find(j=>j.status==='queued');
      if(!j)return {job:null};
      if(env.NODUL_EDITOR_URL && !j.editorialBrief && Date.now()-Date.parse(j.createdAt)<180_000)return {job:null};
      j.status='running';j.lease=crypto.randomUUID();j.until=Date.now()+leaseTime;j.tries++;j.message='Поиск свежих записей';
      j.claimId=attempt;j.editorialApplied=Boolean(j.editorialBrief);
      j.assignment={id:j.id,lease:j.lease,mode:j.mode,voice_mode:j.voiceMode||'original',focus:j.focus||'general',
        source_mode:j.sourceMode||'archive',game:j.game||'all',font_style:j.fontStyle||'auto',font_rules:j.fontRules||{},editorial_brief:j.editorialBrief||'',channels:j.mode==='channels'?(j.channels||s.channels):[],...usedFootage(s.clips)};
      return {job:j.assignment};
    }
    if(d.action==='finish' && s.clips.some(c=>c.id===d.id && equal(c.finishedLease,d.lease)))return {ok:true};
    const j=ensureLease(s,d);
    if(d.action==='pulse'){j.message=String(d.message||j.message).slice(0,200);j.until=Date.now()+leaseTime;return {ok:true};}
    if(d.action==='fail'){j.status='failed';j.message=String(d.message||'Не удалось обработать источник').slice(0,230);s.garbage.push(clipPath(j.id,j.lease));return {ok:true};}
    requireThat(d.action==='finish',400,'Неизвестное действие.');
    const source=String(d.source_url||'');requireThat(/^https:\/\//.test(source),400,'Неизвестный источник.');
    const c={id:j.id,finishedLease:j.lease,storageKey:clipPath(j.id,j.lease),title:String(d.title||'Новый фрагмент').slice(0,180),
      channel:String(d.channel||'').slice(0,70),platform:String(d.platform||'').slice(0,20),duration:Number(d.duration)||0,
      voiceMode:String(d.voice_mode||'').slice(0,64),sourceUrl:source.slice(0,900),createdAt:clock(),status:'pending'};
    c.sourceKind=String(d.source_kind||'').slice(0,40);c.fontStyle=j.fontStyle;
    c.avatarUrl=String(d.avatar_url||'').slice(0,800);
    c.scenes=Array.isArray(d.scenes)?d.scenes.slice(0,12):[];
    c.coverage=d.coverage && typeof d.coverage==='object'?d.coverage:null;
    c.quality=d.quality && typeof d.quality==='object'?d.quality:null;
    queueEvent(env,s,j,'clip.ready');
    j.status='done';j.message='Ролик готов к проверке';s.clips.unshift(c);
    for(const old of s.clips.splice(30))s.garbage.push(old.storageKey);
    return {ok:true};
  });
  if(d.action==='claim'||d.action==='finish'){ctx.waitUntil(sendPending(env,origin));ctx.waitUntil(clearOld(env));ctx.waitUntil(sendEvents(env));ctx.waitUntil(processPublications(env,origin,signedMedia));}
  return json(result);
}
async function media(req,env,id) {
  await checkWorker(req,env);const lease=req.headers.get('X-Streamcut-Lease');
  const {state}=await read(env);ensureLease(state,{id,lease});
  const length=Number(req.headers.get('Content-Length'));
  requireThat(Number.isInteger(length) && length>64 && length<=48*1024*1024,413,'Размер ролика должен быть от 64 байт до 48 МиБ.');
  requireThat(req.headers.get('Content-Type')?.startsWith('video/mp4'),415,'Требуется файл MP4.');
  await env.BUCKET.put(clipPath(id,lease),req.body,{httpMetadata:{contentType:'video/mp4'}});
  return json({ok:true});
}
async function video(req,env,url,id) {
  const exp=url.searchParams.get('expires');
  requireThat(Number(exp)>Date.now()/1000 && equal(hex(await mac(env.MEDIA_KEY,id+':'+exp)),url.searchParams.get('sig')),403,'Ссылка на ролик истекла.');
  const {state}=await read(env);const c=state.clips.find(c=>c.id===id);requireThat(c,404,'Ролик не найден.');
  const obj=req.method==='HEAD'?await env.BUCKET.head(c.storageKey):await env.BUCKET.get(c.storageKey,{range:req.headers});
  requireThat(obj,404,'Видеофайл недоступен.');
  const headers=new Headers({'Content-Type':'video/mp4','Cache-Control':'private, no-store','Accept-Ranges':'bytes'});
  if(obj.range && req.headers.has('Range')){
    const n=obj.range.length??obj.range.suffix,off=obj.range.offset??(obj.size-n);
    headers.set('Content-Length',n);headers.set('Content-Range','bytes '+off+'-'+(off+n-1)+'/'+obj.size);
    return new Response(obj.body,{status:206,headers});
  }
  headers.set('Content-Length',obj.size);return new Response(obj.body??null,{headers});
}
async function webhook(req,env,origin,ctx) {
  requireThat(equal(req.headers.get('X-Telegram-Bot-Api-Secret-Token'),env.HOOK_KEY),403,'Нет доступа.');
  const u=await body(req), m=u.message;
  if(!m || m.chat?.type!=='private' || String(m.from?.id)!==env.OWNER_ID || String(m.chat.id)!==env.OWNER_ID)return json({ok:true});
  const cmd=String(m.text||'').split(/[\s@]/)[0].toLowerCase();
  const message=await change(env,s=>{
    if(s.updates.includes(u.update_id))return null;
    s.updates=[...s.updates,u.update_id].slice(-100);s.activeChat=true;
    if(['/run','/wake','/trending'].includes(cmd)){
      const mode=cmd==='/trending'?'trending':preferredMode(s);
      s.mode=mode;start(s,mode,env);
      return 'Поиск в очереди. Бот пришлёт видео после монтажа.'+(Date.now()-Date.parse(s.lastSeen)<240000?'':' Если Mac спит, он продолжит после пробуждения.');
    }
    if(cmd==='/status')return 'Каналов: '+s.channels.length+'. Роликов: '+s.clips.length+'. '+(s.jobs[0]?.message||'Очередь пуста.');
    return 'StreamCut находит свежие игровые моменты и собирает вертикальные ролики. Добавьте каналы в кабинете или запустите поиск популярных моментов.';
  });
  if(!message)return json({ok:true});
  ctx.waitUntil(sendPending(env,origin));ctx.waitUntil(sendEvents(env));
  return json({method:'sendMessage',chat_id:m.chat.id,text:message,reply_markup:{inline_keyboard:[[{text:'Открыть монтажную',web_app:{url:origin+'/'}}]]}});
}
export async function route(req,env,ctx) {
  const url=new URL(req.url), p=url.pathname, method=req.method;
  if(p==='/api/health')return json({service:'streamcut',storage:!!env.BUCKET,configured:['BOT_TOKEN','OWNER_ID','WORKER_KEY','MEDIA_KEY','HOOK_KEY'].every(k=>!!env[k])});
  if(p==='/api/app'&&method==='POST')return app(req,env,url.origin,ctx);
  if(p==='/api/pair'&&method==='POST')return exchangePair(req,env);
  if(p==='/api/nodul'&&method==='POST')return nodulCallback(req,env);
  if(p==='/api/oauth/google'&&method==='GET')return googleReturn(url,env);
  if(p==='/api/webhook'&&method==='POST')return webhook(req,env,url.origin,ctx);
  if(p==='/api/worker'&&method==='POST')return worker(req,env,url.origin,ctx);
  const match=/^\/api\/(media|video)\/([a-f\d-]{36})$/.exec(p);
  if(match?.[1]==='media' && method==='PUT')return media(req,env,match[2]);
  if(match?.[1]==='video' && ['GET','HEAD'].includes(method))return video(req,env,url,match[2]);
  throw new Fault(404,'Страница не найдена.');
}
export function failure(error) {
  return json({ok:false,error:error instanceof Fault?error.message:'Кабинет временно недоступен.'},error instanceof Fault?error.status:503);
}
