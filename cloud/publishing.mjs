import {encoder,clock,mac,equal,requireThat,Fault,change,read,json} from './shared.mjs';

const googleToken='https://oauth2.googleapis.com/token';
const googleScope=['https://www.googleapis.com/auth/youtube.upload','https://www.googleapis.com/auth/youtube.readonly'];
const igGraph='https://graph.instagram.com/v27.0';
const b64=a=>btoa(String.fromCharCode(...new Uint8Array(a)));
const un64=s=>Uint8Array.from(atob(s),x=>x.charCodeAt(0));
async function vaultKey(env) {
  const raw=await mac(env.MEDIA_KEY,'streamcut:publisher:v1');
  return crypto.subtle.importKey('raw',raw,'AES-GCM',false,['encrypt','decrypt']);
}
async function seal(env,data) {
  const iv=crypto.getRandomValues(new Uint8Array(12));
  const ciphertext=await crypto.subtle.encrypt({name:'AES-GCM',iv},await vaultKey(env),encoder.encode(JSON.stringify(data)));
  return b64(iv)+'.'+b64(ciphertext);
}
async function openSeal(env,blob) {
  const [iv,ct]=blob.split('.');
  return JSON.parse(new TextDecoder().decode(await crypto.subtle.decrypt({name:'AES-GCM',iv:un64(iv)},await vaultKey(env),un64(ct))));
}
async function remote(url,options={}) {
  const r=await fetch(url,{redirect:'error',signal:AbortSignal.timeout(23000),...options});
  let v;try{v=await r.json();}catch{}
  requireThat(r.ok && v && !v.error && v.ok!==false,422,'Площадка отклонила запрос. Проверьте доступ и права публикации.');
  return v;
}
async function telegramMethod(env,method,payload) {
  return (await remote('https://api.telegram.org/bot'+env.BOT_TOKEN+'/'+method,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)})).result;
}
async function saveDestination(env,platform,account,label,credentials) {
  const id=platform+':'+account,secret=credentials?await seal(env,credentials):null;
  await change(env,s=>{
    s.destinations||=[];
    const old=s.destinations.find(x=>x.id===id);
    const data={id,platform,account:String(account),label:String(label).slice(0,90),secret};
    if(old)Object.assign(old,data);
    else {requireThat(s.destinations.length<15,400,'Подключено 15 площадок.');s.destinations.push({...data,automatic:false});}
  });
}
export async function connectOutput(env,d,origin) {
  if(d.provider==='telegram'){
    const channel=String(d.channel||'').trim();
    requireThat(/^(@[A-Za-z0-9_]{5,32}|-100\d{5,16})$/.test(channel),400,'Укажите @имя или ID Telegram-канала.');
    const [bot,chat]=await Promise.all([telegramMethod(env,'getMe',{}),telegramMethod(env,'getChat',{chat_id:channel})]);
    requireThat(chat.type==='channel',400,'Выберите канал для публикаций.');
    const [owner,member]=await Promise.all([env.OWNER_ID,bot.id].map(user_id=>telegramMethod(env,'getChatMember',{chat_id:chat.id,user_id})));
    requireThat(['creator','administrator'].includes(owner.status) && (member.status==='creator'||member.can_post_messages),422,'Владелец кабинета и бот должны быть администраторами канала с правом публикации.');
    await saveDestination(env,'telegram',chat.id,chat.title||channel,null);
    return {};
  }
  if(d.provider==='instagram'){
    const token=String(d.token||'').trim();
    requireThat(token.length>=20 && token.length<=4000,400,'Нужен токен профессионального аккаунта Instagram.');
    const data=await remote(igGraph+'/me?fields=user_id,username',{headers:{Authorization:'Bearer '+token}});
    requireThat(/^\d+$/.test(data.user_id||data.id) && !!data.username,422,'Не удалось определить профессиональный аккаунт.');
    await saveDestination(env,'instagram',data.user_id||data.id,'@'+data.username,{token});return {};
  }
  requireThat(d.provider==='youtube',400,'Неизвестная площадка.');
  let clientId=d.clientId||env.GOOGLE_CLIENT_ID,secret=d.clientSecret||env.GOOGLE_CLIENT_SECRET;
  if(!clientId||!secret){const old=(await read(env)).state.googleApp;if(old){const stored=await openSeal(env,old);clientId=stored.clientId;secret=stored.secret;}}
  requireThat(typeof clientId==='string' && clientId.endsWith('.apps.googleusercontent.com') && typeof secret==='string' && secret.length>5 && secret.length<1200,400,'Введите данные веб-приложения Google OAuth.');
  const nonce=crypto.randomUUID()+crypto.randomUUID(),appSecret=await seal(env,{clientId,secret});
  await change(env,s=>{s.googleApp=appSecret;s.oauth={nonce,until:Date.now()+600_000};});
  const url=new URL('https://accounts.google.com/o/oauth2/v2/auth');
  url.search=new URLSearchParams({client_id:clientId,redirect_uri:origin+'/api/oauth/google',response_type:'code',scope:googleScope.join(' '),access_type:'offline',prompt:'consent',state:nonce});
  return {authorizeUrl:url.href};
}
export async function googleReturn(url,env) {
  const state=await change(env,s=>{
    requireThat(s.oauth && s.oauth.until>Date.now() && equal(s.oauth.nonce,url.searchParams.get('state')),403,'Запустите подключение из монтажной снова.');
    delete s.oauth;return s.googleApp;
  });
  requireThat(!url.searchParams.get('error') && url.searchParams.get('code'),400,'Подключение Google отменено.');
  const {clientId,secret}=await openSeal(env,state);
  const tokens=await remote(googleToken,{method:'POST',body:new URLSearchParams({code:url.searchParams.get('code'),grant_type:'authorization_code',client_id:clientId,client_secret:secret,redirect_uri:url.origin+'/api/oauth/google'})});
  requireThat(tokens.refresh_token && googleScope.every(scope=>String(tokens.scope||'').split(' ').includes(scope)),422,'Для публикации нужны права на загрузку видео и чтение канала.');
  const profile=await remote('https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true',{headers:{Authorization:'Bearer '+tokens.access_token}});
  const channel=profile.items?.[0];requireThat(channel?.id,422,'К этому аккаунту Google не привязан YouTube-канал.');
  await saveDestination(env,'youtube',channel.id,channel.snippet.title,{refresh:tokens.refresh_token,clientId,secret});
  return new Response('YouTube подключён. Можно вернуться в монтажную в Telegram.',{headers:{'Content-Type':'text/plain; charset=utf-8','Cache-Control':'no-store','Referrer-Policy':'no-referrer'}});
}
export function enqueuePublication(state,clip,destination) {
  requireThat(clip?.status==='approved' && destination,409,'Сначала одобрите ролик и подключите площадку.');
  state.publications||=[];
  const id=clip.id+'/'+destination.id;
  if(!state.publications.some(p=>p.id===id)){
    state.publications.push({id,clipId:clip.id,destId:destination.id,status:'queued',next:0});
  }
}
export function publicOutputs(s,env) {
  return {
    destinations:(s.destinations||[]).map(({id,platform,label,automatic})=>({id,platform,label,automatic})),
    publications:(s.publications||[]).slice(-100).map(({clipId,destId,status,detail,receipt})=>({clipId,destId,status,detail,receipt})),
    googleConfigured:!!(s.googleApp||env.GOOGLE_CLIENT_ID&&env.GOOGLE_CLIENT_SECRET)
  };
}
async function googleUpload(env,dest,clip) {
  const {refresh,clientId,secret}=await openSeal(env,dest.secret);
  const {access_token}=await remote(googleToken,{method:'POST',body:new URLSearchParams({refresh_token:refresh,client_id:clientId,client_secret:secret,grant_type:'refresh_token'})});
  const file=await env.BUCKET.get(clip.storageKey);
  requireThat(file,404,'Видеофайл больше не доступен.');
  const start=await fetch('https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status',{method:'POST',redirect:'error',headers:{Authorization:'Bearer '+access_token,'Content-Type':'application/json','X-Upload-Content-Type':'video/mp4','X-Upload-Content-Length':String(file.size)},body:JSON.stringify({snippet:{title:clip.title.slice(0,100),description:'Источник: '+clip.channel+'\n'+clip.sourceUrl,categoryId:'20'},status:{privacyStatus:'public'}})});
  requireThat(start.ok && start.headers.get('Location'),422,'YouTube не открыл загрузку.');
  const upload=new URL(start.headers.get('Location'));
  requireThat(upload.protocol==='https:' && (upload.hostname==='googleapis.com'||upload.hostname.endsWith('.googleapis.com')),422,'Некорректный адрес загрузки YouTube.');
  const done=await remote(upload,{method:'PUT',headers:{'Content-Type':'video/mp4','Content-Length':String(file.size)},body:await file.arrayBuffer()});
  requireThat(done.id,422,'YouTube не вернул ID видео.');
  return {status:'sent',receipt:String(done.id)};
}
async function sendSocial(env,origin,clip,dest,task,signedMedia) {
  if(dest.platform==='youtube')return googleUpload(env,dest,clip);
  if(dest.platform==='telegram'){
    const result=await telegramMethod(env,'sendVideo',{chat_id:dest.account,video:await signedMedia(env,origin,clip.id),supports_streaming:true,caption:clip.title+'\n'+clip.channel+'\n'+clip.sourceUrl});
    return {status:'sent',receipt:String(result.message_id)};
  }
  const {token}=await openSeal(env,dest.secret);
  const headers={Authorization:'Bearer '+token};
  if(!task.container){
    const value=await remote(igGraph+'/'+dest.account+'/media',{method:'POST',headers,body:new URLSearchParams({media_type:'REELS',video_url:await signedMedia(env,origin,clip.id),caption:clip.title+'\nИсточник: '+clip.channel})});
    requireThat(value.id,422,'Instagram не зарегистрировал видео.');
    return {status:'processing',container:value.id,next:Date.now()+60000};
  }
  const check=await remote(igGraph+'/'+task.container+'?fields=status_code',{headers});
  if(check.status_code==='IN_PROGRESS')return {status:'processing',next:Date.now()+60000};
  requireThat(check.status_code==='FINISHED',422,'Instagram не обработал файл.');
  const result=await remote(igGraph+'/'+dest.account+'/media_publish',{method:'POST',headers,body:new URLSearchParams({creation_id:task.container})});
  requireThat(result.id,422,'Instagram не вернул ID публикации.');
  return {status:'sent',receipt:String(result.id)};
}
export async function processPublications(env,origin,signedMedia) {
  const now=Date.now();
  const find=s=>(s.publications||[]).find(p=>(['queued','processing'].includes(p.status)&&p.next<=now)||(p.status==='sending'&&p.next<=now));
  if(!find((await read(env)).state))return;
  const work=await change(env,s=>{
    const p=find(s);if(!p)return null;
    if(p.status==='sending'){
      p.status='uncertain';p.detail='Ответ площадки не получен. Проверьте публикации в аккаунте.';return null;
    }
    const clip=s.clips.find(c=>c.id===p.clipId),dest=s.destinations?.find(d=>d.id===p.destId);
    if(!dest||clip?.status!=='approved'){p.status='cancelled';return null;}
    p.status='sending';p.next=now+300_000;p.attempt=crypto.randomUUID();return {clip,dest,task:{...p}};
  });
  if(!work)return;
  let result;
  try {result=await sendSocial(env,origin,work.clip,work.dest,work.task,signedMedia);}
  catch(error){result=error instanceof Fault?{status:'failed',detail:error.message}:{status:'uncertain',detail:'Нет подтверждения площадки. Проверьте канал перед повторной отправкой.'};}
  await change(env,s=>{const p=s.publications.find(v=>v.id===work.task.id);if(p?.attempt===work.task.attempt)Object.assign(p,result);});
}
