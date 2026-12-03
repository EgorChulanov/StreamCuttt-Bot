import {clock,hex,mac,equal,requireThat,read,change,json,body} from './shared.mjs';

const stages = {
  'job.requested': {variable:'NODUL_EDITOR_URL', result:'brief'},
  'clip.ready': {variable:'NODUL_REVIEW_URL', result:'review'}
};
export function queueEvent(env,state,job,event) {
  if (!env[stages[event].variable]) return;
  const id=job.id+':'+event;
  state.events ||= [];
  state.events=state.events.filter(e=>e.expires>Date.now());
  if (state.events.some(e=>e.id===id)) return;
  state.events.push({id,jobId:job.id,event,attempts:0,next:0,expires:Date.now()+24*3600_000});
}
async function eventTicket(env,e) {
  return hex(await mac(env.MEDIA_KEY,'nodul:v1:'+e.id+':'+e.expires));
}
function eventContext(s,e) {
  const j=s.jobs.find(j=>j.id===e.jobId),c=s.clips.find(c=>c.id===e.jobId);
  if(!j)return null;
  return {ok:true,event:e.event,status:j.status,topic:j.focus,game:j.game,source_mode:j.sourceMode,mode:j.mode,voice:j.voiceMode,
    channels:(j.channels||[]).map(c=>c.handle),font:j.fontStyle,
    clip:c?{title:c.title,channel:c.channel,duration:c.duration,scenes:c.scenes,quality:c.quality,coverage:c.coverage}:null};
}
function outbound(s,e){
  return {event:e.event,event_id:e.id,job_id:e.jobId,context:eventContext(s,e)};
}
function unpackResult(raw) {
  let v=raw;
  for(let i=0;i<3;i++){
    if(typeof v==='string'){try{v=JSON.parse(v);}catch{return null;}continue;}
    if(v && typeof v==='object' && !v.action && v.body){v=v.body;continue;}
    break;
  }
  return v && typeof v==='object'?v:null;
}
function applyOutcome(s,e,input) {
  const result=unpackResult(input);
  if (!result || result.job_id!==e.jobId || result.event_id!==e.id || result.action!==stages[e.event].result ||
      typeof result.note!=='string' || result.note.trim().length<2)return false;
  if(e.resultAt)return true;
  const j=s.jobs.find(x=>x.id===e.jobId);if(!j)return false;
  const note=result.note.trim().slice(0,1200);
  if(result.action==='brief')j.editorialBrief=note;
  else{
    const clip=s.clips.find(x=>x.id===e.jobId);if(!clip||j.status!=='done')return false;
    clip.nodulReview={decision:String(result.decision||'review').slice(0,64),note};
  }
  e.resultAt=clock();return true;
}
export function retryEvent(env,s,job,event){
  queueEvent(env,s,job,event);
  const e=s.events?.find(x=>x.id===job.id+':'+event);
  if(!e || e.resultAt || (e.lastAttemptAt && Date.now()-Date.parse(e.lastAttemptAt)<30000))return;
  Object.assign(e,{next:0,attempts:0,receivedAt:null,relayUntil:0,relayTries:0,httpStatus:null,relayStatus:null,relayLease:null});
}
export async function sendEvents(env) {
  if (!env.NODUL_EDITOR_URL && !env.NODUL_REVIEW_URL) return;
  const due=e=>!e.resultAt && e.next<=Date.now() && e.expires>Date.now() && e.attempts<6 && env[stages[e.event].variable];
  if (!(await read(env)).state.events?.some(due)) return;
  const event=await change(env,s=>{
    const e=s.events?.find(due);
    if (e){e.attempts++;e.lastAttemptAt=clock();e.next=Date.now()+Math.min(60,2**e.attempts)*60_000;}
    return e;
  });
  if(!event)return;
  const target=new URL(env[stages[event.event].variable]);
  if(target.protocol!=='https:')return;
  const payload=outbound((await read(env)).state,event);
  try {
    const response=await fetch(target,{method:'POST',redirect:'error',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload),signal:AbortSignal.timeout(20000)});
    const answer=response.ok?(await response.text()).slice(0,16000):'';
    await change(env,s=>{const e=s.events.find(v=>v.id===event.id);if(e){e.httpStatus=response.status;if(response.ok){e.receivedAt=clock();applyOutcome(s,e,answer);}}});
  }catch {
    await change(env,s=>{const e=s.events.find(v=>v.id===event.id);if(e)e.httpStatus=0;});
  }
}
export async function nodulCallback(req,env) {
  const input=await body(req);
  requireThat(typeof input.job_id==='string' && typeof input.ticket==='string',403,'Недействительный билет.');
  const {state}=await read(env);
  let event;
  for(const e of state.events || []) {
    if(e.jobId===input.job_id && e.expires>Date.now() && equal(await eventTicket(env,e),input.ticket)){event=e;break;}
  }
  requireThat(event,403,'Билет недействителен или истёк.');
  const job=state.jobs.find(j=>j.id===event.jobId);
  requireThat(job,404,'Задание не найдено.');
  if(input.action==='lookup'){
    const clip=state.clips.find(c=>c.id===job.id);
    return json({ok:true,event:event.event,status:job.status,topic:job.focus,game:job.game,source_mode:job.sourceMode,
      mode:job.mode,voice:job.voiceMode,channels:(job.channels||[]).map(c=>c.handle),font:job.fontStyle,
      clip:clip?{title:clip.title,channel:clip.channel,duration:clip.duration,scenes:clip.scenes,quality:clip.quality,coverage:clip.coverage}:null});
  }
  requireThat(input.action===stages[event.event].result,400,'Действие не соответствует событию.');
  const note=String(input.note||'').trim().slice(0,1200);
  requireThat(note.length>=2,400,'Нужен текст заключения.');
  await change(env,s=>{
    const e=s.events.find(e=>e.id===event.id);
    requireThat(e && e.expires>Date.now(),403,'Билет истёк.');
    if(e.resultAt)return;
    const current=s.jobs.find(j=>j.id===e.jobId);
    if(input.action==='brief')current.editorialBrief=note;
    else {
      const c=s.clips.find(c=>c.id===current.id);
      requireThat(c && current.status==='done',409,'Ролик ещё не готов.');
      c.nodulReview={note,decision:String(input.decision||'review').slice(0,64)};
    }
    e.resultAt=clock();
  });
  return json({ok:true});
}

export async function nextRelayEvent(env,input,deviceId='primary') {
  const now=Date.now();
  const allowed=Array.isArray(input.events)?input.events.filter(x=>stages[x]):[];
  const due=e=>allowed.includes(e.event) && !e.resultAt && e.expires>now &&
    (e.httpStatus===0 || (e.httpStatus>=400) || e.attempts>0 && now-Date.parse(e.lastAttemptAt)>30000) &&
    (!e.relayUntil || e.relayUntil<=now) && (e.relayTries||0)<5;
  if(!(await read(env)).state.events?.some(due))return json({event:null});
  const e=await change(env,s=>{
    const e=s.events?.find(due);
    if(e){e.relayLease=crypto.randomUUID();e.relayDevice=deviceId;e.relayUntil=now+150000;e.relayTries=(e.relayTries||0)+1;}
    return e;
  });
  if(!e)return json({event:null});
  return json({event:outbound((await read(env)).state,e),lease:e.relayLease,target:env[stages[e.event].variable]});
}
export async function recordRelay(env,input,deviceId='primary') {
  await change(env,s=>{
    const e=s.events?.find(e=>e.id===input.event_id && equal(e.relayLease,input.lease) && (e.relayDevice||'primary')===deviceId);
    requireThat(e,409,'Выдача события истекла.');
    const status=Number(input.status)||0;e.relayStatus=status;
    if(status>=200 && status<300){e.receivedAt=clock();applyOutcome(s,e,input.result);}
  });
  return json({ok:true});
}
