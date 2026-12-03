import test from 'node:test';
import assert from 'node:assert/strict';
import {createHmac} from 'node:crypto';
import {route,failure} from './service.mjs';

function fixture(){
  const objects=new Map();
  const BUCKET={
    async get(k) {
      const o=objects.get(k);
      return o&&{etag:o.etag,json:async()=>JSON.parse(o.body)};
    },
    async put(k,body,opts={}) {
      const old=objects.get(k);
      if(opts.onlyIf?.etagMatches && opts.onlyIf.etagMatches!==old?.etag)return null;
      if(opts.onlyIf?.etagDoesNotMatch==='*' && old)return null;
      const o={etag:crypto.randomUUID(),body};objects.set(k,o);return o;
    },
    async head(k){return objects.get(k);},async delete(keys){for(const k of keys)objects.delete(k);}
  };
  const env={BUCKET,BOT_TOKEN:'test-bot',OWNER_ID:'123',MEDIA_KEY:'test-media',WORKER_KEY:'test-worker',HOOK_KEY:'test-hook'};
  function login(id,offset=0) {
    const p=new URLSearchParams({auth_date:String(Math.floor(Date.now()/1000)+offset),user:JSON.stringify({id})});p.sort();
    const key=createHmac('sha256','WebAppData').update(env.BOT_TOKEN).digest();
    p.set('hash',createHmac('sha256',key).update([...p].map(([k,v])=>k+'='+v).join('\n')).digest('hex'));return p.toString();
  }
  async function call(path,data,headers={}){
    const req=new Request('https://studio.test'+path,{method:'POST',headers,body:JSON.stringify(data)});
    let response;try{response=await route(req,env,{waitUntil:()=>{}});}catch(e){response=failure(e);}
    return {status:response.status,data:await response.json()};
  }
  const app=(action,fields={})=>call('/api/app',{initData:login(123),action,...fields});
  const worker=(action,fields={})=>call('/api/worker',{action,...fields},{Authorization:'Bearer test-worker'});
  return {login,app,worker,call,objects,env};
}
test('owner views studio and can manage channel list', async()=>{
  const f=fixture();
  assert.equal((await f.app('state',{initData:f.login(99)})).status,403);
  assert.equal((await f.app('state',{initData:f.login(123,-86400)})).status,401);
  assert.equal((await f.app('state',{initData:''})).status,401);
  const add=await f.app('add',{platform:'youtube',handle:'@IGN'});
  assert.equal(add.data.state.channels[0].handle,'IGN');
  await f.app('remove',{id:'youtube:ign'});
  assert.equal((await f.app('state')).data.state.channels.length,0);
});
test('queued offline command survives until claimed, captures choices and lease',async()=>{
  const f=fixture();
  const request=await f.app('run',{mode:'trending',voiceMode:'original',focus:'secrets'});
  assert.equal(request.data.state.worker.online,false);
  const repeat=await f.app('run',{mode:'trending',voiceMode:'original',focus:'secrets'});
  assert.equal(repeat.data.state.jobs.length,1);
  const {job}= (await f.worker('claim')).data;
  assert.equal(job.focus,'secrets');assert.equal(job.voice_mode,'original');assert.equal(job.channels.length,0);
  assert.equal((await f.worker('claim')).data.job,null);
  assert.equal((await f.worker('pulse',{id:job.id,lease:job.lease})).status,200);
  const old=f.objects.get('studio/v1.json');const state=JSON.parse(old.body);
  state.jobs[0].until=Date.now()-1;old.body=JSON.stringify(state);
  const retry=(await f.worker('claim')).data.job;
  assert.notEqual(job.lease,retry.lease);
  assert.equal((await f.worker('pulse',{id:job.id,lease:job.lease})).status,409);
});
test('background polling creates one scheduled job for saved channels',async()=>{
  const f=fixture();await f.app('add',{platform:'twitch',handle:'PGL'});
  await f.app('schedule',{enabled:true,mode:'channels'});
  const record=f.objects.get('studio/v1.json');const s=JSON.parse(record.body);
  s.next=Date.now()-100;s.focus='secrets';s.voiceMode='original';record.body=JSON.stringify(s);
  const job=(await f.worker('claim')).data.job;
  assert.equal(job.channels[0].handle,'PGL');assert.equal(job.mode,'channels');assert.equal(job.focus,'secrets');
  assert.equal((await f.worker('claim')).data.job,null);
});

test('repeat archive jobs skip only scenes previously rendered; legacy clips stay excluded',async()=>{
  const f=fixture();
  await f.app('run',{mode:'trending'});
  const record=f.objects.get('studio/v1.json'),state=JSON.parse(record.body);
  const archive='https://www.youtube.com/watch?v=stream',old='https://www.twitch.tv/old';
  state.clips=[
    {sourceKind:'replay',sourceUrl:archive,scenes:[{source_start:28,source_end:32}]},
    {sourceKind:'replay',sourceUrl:archive,scenes:[{source_start:111,source_end:119}]},
    {sourceUrl:old}
  ];
  record.body=JSON.stringify(state);
  const {job}=(await f.worker('claim')).data;
  assert.deepEqual(job.exclude_urls,[old]);
  assert.deepEqual(job.exclude_windows,{[archive]:[[28,32],[111,119]]});
});
test('retry keeps a failed job and preferences, grants a fresh lease, and never duplicates it',async()=>{
  const f=fixture();await f.app('run',{mode:'trending',voiceMode:'dub_female'});
  const first=(await f.worker('claim')).data.job;
  await f.worker('fail',{id:first.id,lease:first.lease,message:'Временный сбой'});
  await f.app('settings',{voiceMode:'dub_male'});
  await f.app('retryJob',{id:first.id});
  const state=(await f.app('retryJob',{id:first.id})).data.state;
  assert.equal(state.jobs.length,1);assert.equal(state.jobs[0].status,'queued');
  const second=(await f.worker('claim')).data.job;
  assert.equal(second.id,first.id);assert.equal(second.voice_mode,'dub_female');
  assert.notEqual(first.lease,second.lease);
});

test('automatic search remembers trending even when a Twitch channel is saved',async()=>{
  const f=fixture();await f.app('add',{platform:'twitch',handle:'PGL'});
  await f.app('run',{mode:'trending',voiceMode:'original',focus:'secrets'});
  await f.app('schedule',{enabled:true});
  const record=f.objects.get('studio/v1.json');const s=JSON.parse(record.body);
  s.jobs[0].status='done';s.next=Date.now()-100;record.body=JSON.stringify(s);
  const job=(await f.worker('claim')).data.job;
  assert.equal(job.mode,'trending');assert.deepEqual(job.channels,[]);assert.equal(job.focus,'secrets');
});

test('retry after a lost claim response returns the same lease only to the matching attempt',async()=>{
  const f=fixture(), id=crypto.randomUUID();await f.app('run',{mode:'trending'});
  const first=(await f.worker('claim',{requestId:id})).data;
  assert.equal((await f.worker('claim',{requestId:crypto.randomUUID()})).data.job,null);
  assert.deepEqual((await f.worker('claim',{requestId:id})).data,first);
});

test('offline schedule can be disabled; changing archive options does not replace personal channels',async()=>{
  const f=fixture();await f.app('add',{platform:'twitch',handle:'loserfruit'});
  let r=await f.app('settings',{mode:'trending',sourceMode:'archive',game:'gta',voiceMode:'dub_female',fontStyle:'gta'});
  assert.equal(r.data.state.channels[0].handle,'loserfruit');
  const rec=f.objects.get('studio/v1.json');let s=JSON.parse(rec.body);s.next=0;rec.body=JSON.stringify(s);
  assert.equal((await f.worker('claim')).data.job,null);
  await f.app('run',{mode:'trending'});const j=(await f.worker('claim')).data.job;
  assert.deepEqual([j.voice_mode,j.source_mode,j.game,j.font_style],['dub_female','archive','gta','gta']);assert.deepEqual(j.channels,[]);
  assert.equal((await f.app('settings',{voiceMode:'bad'})).status,400);
});
test('an expiring code pairs one Mac and revocation removes access',async()=>{
  const f=fixture(),code=(await f.app('pair')).data.pairCode;
  const result=await f.call('/api/pair',{code,label:'Second Mac'});assert.equal(result.status,200);
  assert.equal((await f.call('/api/pair',{code})).status,403);
  const headers={Authorization:'Bearer '+result.data.workerKey};
  assert.equal((await f.call('/api/worker',{action:'claim'},headers)).status,200);
  const owner=(await f.app('state')).data.state;assert.equal(owner.devices[0].label,'Second Mac');assert.ok(!JSON.stringify(owner).includes(result.data.workerKey));
  const relay={action:'relayNext',events:['job.requested']};
  assert.equal((await f.call('/api/worker',relay,headers)).status,403);
  await f.app('deviceRelay',{id:owner.devices[0].id,enabled:true});
  assert.equal((await f.call('/api/worker',relay,headers)).status,200);
  await f.app('deviceRelay',{id:owner.devices[0].id,enabled:false});
  assert.equal((await f.call('/api/worker',relay,headers)).status,403);
  await f.app('unlinkDevice',{id:owner.devices[0].id});assert.equal((await f.call('/api/worker',{action:'claim'},headers)).status,403);
});
test('Nodul receives only scoped context and a matching returned brief reaches the worker',async()=>{
  const f=fixture();f.env.NODUL_EDITOR_URL='https://fixture.invalid/webhook';const {sendEvents}=await import('./events.mjs');
  const old=global.fetch;let event;global.fetch=async(u,opts)=>{
    event=JSON.parse(opts.body);return Response.json({...event,action:'brief',note:'Установить место действия по источнику'});
  };
  try {
    await f.app('run',{mode:'trending'});for(let i=0;i<6 && !event;i++){await sendEvents(f.env);await new Promise(r=>setTimeout(r,2));}
    assert.equal(event.event,'job.requested');assert.equal(event.context.topic,'secrets');assert.equal(event.ticket,undefined);
    await new Promise(r=>setTimeout(r,8));assert.match((await f.worker('claim')).data.job.editorial_brief,/место действия/);
    assert.equal((await f.call('/api/nodul',{...event,ticket:'fake',action:'lookup'})).status,403);
  }finally{global.fetch=old;}
});
test('Telegram channel requires two admin checks and publishing requires explicit approval',async()=>{
  const f=fixture(),old=global.fetch,api=await import('./publishing.mjs');let sent=0;
  global.fetch=async(raw,options)=>{
    const url=String(raw),d=JSON.parse(options.body);
    if(url.endsWith('/getMe'))return Response.json({ok:true,result:{id:500}});
    if(url.endsWith('/getChat'))return Response.json({ok:true,result:{id:-100112233,type:'channel',title:'Канал'}});
    if(url.endsWith('/getChatMember'))return Response.json({ok:true,result:d.user_id===500?{status:'administrator',can_post_messages:true}:{status:'creator'}});
    if(url.endsWith('/sendVideo')){sent++;return Response.json({ok:true,result:{message_id:42}});}
    throw Error('unknown provider');
  };
  try{
    const connected=await f.app('connect',{provider:'telegram',channel:'@example'});
    const dest=connected.data.state.destinations[0];assert.equal(dest.automatic,false);
    const row=f.objects.get('studio/v1.json'),stored=JSON.parse(row.body);
    stored.clips.push({id:'clip',title:'Ролик',channel:'канал',status:'pending',sourceUrl:'https://www.youtube.com/watch?v=example'});row.body=JSON.stringify(stored);
    assert.equal((await f.app('publish',{id:'clip',destination:dest.id})).status,409);
    await f.app('review',{id:'clip',decision:'approved'});assert.equal(sent,0);
    await f.app('publish',{id:'clip',destination:dest.id});await f.app('publish',{id:'clip',destination:dest.id});
    await api.processPublications(f.env,'https://test',async()=> 'https://test.mp4');await new Promise(r=>setTimeout(r,10));assert.equal(sent,1);
  }finally{global.fetch=old;}
});
test('Google OAuth channel persists encrypted; refresh and video upload target the authorized channel',async()=>{
  const f=fixture(),old=global.fetch;let uploaded=0;
  global.fetch=async(raw,opts)=>{
    const url=String(raw);
    if(url==='https://oauth2.googleapis.com/token')return Response.json({access_token:'access',refresh_token:'private-refresh-test',scope:'https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly'});
    if(url.includes('channels?'))return Response.json({items:[{id:'UCfixture',snippet:{title:'Studio'}}]});
    if(url.includes('/upload/youtube/'))return new Response(null,{headers:{Location:'https://www.googleapis.com/chunk'}});
    if(url.endsWith('/chunk')){assert.ok(opts.body.byteLength);uploaded++;return Response.json({id:'fixture-video'});}
    throw Error('unexpected request');
  };
  try{
    const c=await f.app('connect',{provider:'youtube',clientId:'test.apps.googleusercontent.com',clientSecret:'fixture-client-secret'});
    const nonce=new URL(c.data.authorizeUrl).searchParams.get('state');
    const cb=await route(new Request('https://studio.test/api/oauth/google?state='+nonce+'&code=ok'),f.env,{waitUntil(){}});
    assert.equal(cb.status,200);
    const state=(await f.app('state')).data.state;assert.equal(state.destinations[0].label,'Studio');
    const record=f.objects.get('studio/v1.json');assert.ok(!record.body.includes('private-refresh-test')&&!record.body.includes('fixture-client-secret'));
    const s=JSON.parse(record.body);s.clips.push({id:'clip',storageKey:'file',status:'approved',title:'Demo',channel:'test',sourceUrl:'https://www.twitch.tv/example'});record.body=JSON.stringify(s);
    const oldGet=f.env.BUCKET.get;f.env.BUCKET.get=async k=>k==='file'?{size:180,arrayBuffer:async()=>new Uint8Array(180).buffer}:oldGet(k);
    await f.app('publish',{id:'clip',destination:state.destinations[0].id});
    await new Promise(r=>setTimeout(r,20));
    assert.equal(uploaded,1);assert.equal((await f.app('state')).data.state.publications[0].receipt,'fixture-video');
  }finally{global.fetch=old;}
});
test('Instagram waits for the provider to finish processing the reel',async()=>{
  const f=fixture(),old=global.fetch;let sent=0,status='IN_PROGRESS';
  const pub=await import('./publishing.mjs');
  global.fetch=async(raw)=>{
    const path=new URL(raw).pathname;
    if(path.endsWith('/me'))return Response.json({user_id:'987',username:'example'});
    if(path.endsWith('/media'))return Response.json({id:'555'});
    if(path.endsWith('/555'))return Response.json({status_code:status});
    if(path.endsWith('/media_publish')){sent++;return Response.json({id:'777'});}
    throw Error('unexpected request');
  };
  try{
    const c=await f.app('connect',{provider:'instagram',token:'private-instagram-token-fixture'});
    const id=c.data.state.destinations[0].id;
    let obj=f.objects.get('studio/v1.json');assert.ok(!obj.body.includes('private-instagram-token'));
    let state=JSON.parse(obj.body);state.clips.push({id:'clip',status:'approved',title:'Test',channel:'IGN'});obj.body=JSON.stringify(state);
    await f.app('publish',{id:'clip',destination:id});await new Promise(r=>setTimeout(r,12));
    async function tick(){obj=f.objects.get('studio/v1.json');state=JSON.parse(obj.body);state.publications[0].next=0;obj.body=JSON.stringify(state);await pub.processPublications(f.env,'https://studio.test',async()=> 'https://studio.test/video');}
    await tick();assert.equal(sent,0);status='FINISHED';await tick();await tick();assert.equal(sent,1);
    assert.equal((await f.app('state')).data.state.publications[0].receipt,'777');
  }finally{global.fetch=old;}
});
test('per-game font rules survive scheduled jobs and the active assignment is immutable',async()=>{
  const f=fixture();await f.app('fontRule',{name:'Fortnite',style:'sport'});
  await f.app('run',{mode:'trending',fontStyle:'auto'});
  await f.app('fontRule',{name:'Fortnite',style:'neutral'});
  const j=(await f.worker('claim')).data.job;assert.equal(j.font_rules.fortnite,'sport');
  assert.equal((await f.app('state')).data.state.fontRules.fortnite,'neutral');
  assert.equal((await f.app('fontRule',{name:'Fortnite',style:'auto'})).data.state.fontRules.fortnite,undefined);
});
test('primary Mac can relay a network failure once without changing event permissions',async()=>{
  const f=fixture();const prior=global.fetch;global.fetch=async()=>{throw new TypeError('network');};f.env.NODUL_REVIEW_URL='https://fixture.invalid/hook';
  try{
    await f.app('settings',{game:'gta'});
    const row=f.objects.get('studio/v1.json'),state=JSON.parse(row.body);
    state.jobs=[{id:'draft',status:'done'}];state.clips=[{id:'draft',status:'pending'}];row.body=JSON.stringify(state);
    await f.app('recheck',{id:'draft'});await new Promise(r=>setTimeout(r,10));
    const relay=await f.worker('relayNext',{events:['clip.ready']});assert.equal(relay.data.event.event,'clip.ready');
    assert.equal((await f.worker('relayNext',{events:['clip.ready']})).data.event,null);
    assert.equal(relay.data.event.ticket,undefined);
    await f.worker('relayAck',{event_id:relay.data.event.event_id,lease:relay.data.lease,status:200,result:{...relay.data.event,job_id:'other',action:'review',note:'wrong'}});
    assert.equal((await f.app('state')).data.state.clips[0].nodulReview,undefined);
    await f.worker('relayAck',{event_id:relay.data.event.event_id,lease:relay.data.lease,status:200,result:{...relay.data.event,action:'review',note:'Требуется просмотр редактора'}});
    assert.equal((await f.app('state')).data.state.clips[0].nodulReview.note,'Требуется просмотр редактора');
  }finally{global.fetch=prior;}
});
