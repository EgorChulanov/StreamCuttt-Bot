"use strict";
const el = (id) => document.getElementById(id);
const queryAll = (selector) => [...document.querySelectorAll(selector)];
const statusNames = {queued:"В очереди",running:"В работе",done:"Завершён",failed:"Ошибка"};
const reviewNames = {pending:"На проверке", approved:"Одобрен", rejected:"Отклонён"};
const brandColor = "#111923";
const views = ["home","channels","clips","connections"];
let studioState = null;
let mode = "channels";
let platform = "twitch";
let booted = false;
let initData = "";
let changing = false;
let dirtyMode = false;
let dirtyVoice = false;
let dirtyFocus = false;
let refreshNumber = 0;
let noticeTimer;
let confirmRemoval = "";
let clipFingerprint = "";
let jobFingerprint = "";
let channelFingerprint = "";
let authLost = false;

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined && text !== null) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function toast(text, error = false) {
  const box = el("feedback");
  clearTimeout(noticeTimer);
  box.classList.toggle("error", error);
  box.textContent = text;
  box.hidden = false;
  noticeTimer = setTimeout(() => {box.hidden = true;}, error ? 6500 : 3500);
}

function showProblem(message) {
  el("startup").hidden = true;
  el("landing").hidden = true;
  el("studio").hidden = true;
  el("problem-text").textContent = message;
  el("problem").hidden = false;
}

function switchView(name) {
  if (!views.includes(name)) return;
  for (const id of views) el(id).hidden = id !== name;
  for (const button of queryAll("[data-view]")) {
    if (button.dataset.view === name) button.setAttribute("aria-current","page");
    else button.removeAttribute("aria-current");
  }
  if (name === "clips") renderClips();
  window.scrollTo({top:0,behavior:"instant"});
}

async function request(action, extras = {}) {
  const response = await fetch("/api/app", {
    method:"POST", cache:"no-store", headers:{"Content-Type":"application/json"},
    body:JSON.stringify({action, initData, ...extras}),
    signal:AbortSignal.timeout(26000)
  });
  const data = await response.json().catch(() => null);
  if (!response.ok || !data || data.ok === false) {
    if (response.status === 401 || response.status === 403) {
      authLost = true;
      studioState = null;
      for (const id of ["jobs","channel-list","clip-list"]) el(id).replaceChildren();
      clipFingerprint = channelFingerprint = jobFingerprint = "";
      showProblem(response.status === 401 ? "Откройте кабинет ещё раз из меню бота в Telegram." : "У этого аккаунта Telegram нет доступа к кабинету.");
    }
    const message = typeof data?.error === "string" ? data.error : "Сервис временно недоступен. Попробуйте ещё раз.";
    throw new Error(message);
  }
  return data;
}

function formatError(error) {
  if (error instanceof TypeError || error.name === "TimeoutError" || error.name === "AbortError")
    return "Нет ответа от сервера. Проверьте соединение и повторите.";
  return error.message;
}

function formatTime(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString("ru-RU",{day:"numeric",month:"short",hour:"2-digit",minute:"2-digit"});
}

function stamp(value) {
  if (Number.isFinite(value)) return value;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : 0;
}

function recent(items) {
  return [...items].sort((a,b) => stamp(b.createdAt) - stamp(a.createdAt));
}

function mediaUrl(value) {
  if (typeof value !== "string" || !value) return null;
  try {
    const url = new URL(value, location.origin);
    if (url.username || url.password) return null;
    return url.origin === location.origin || url.protocol === "https:" ? url.href : null;
  } catch {return null;}
}

function chatLink(value) {
  const href = mediaUrl(value);
  if (!href) return null;
  const url = new URL(href);
  return url.protocol === "https:" && ["t.me","telegram.me"].includes(url.hostname) ? href : null;
}

function sourceLink(value) {
  const href = mediaUrl(value);
  if (!href) return null;
  const url = new URL(href);
  const hosts = ["youtube.com","youtu.be","twitch.tv"];
  return url.protocol === "https:" && hosts.some((host) => url.hostname === host || url.hostname.endsWith("." + host)) ? href : null;
}

function settings() {
  return {mode,voiceMode:el("voice").value,focus:el("focus").value,
    game:el("game").value,fontStyle:el("fontStyle").value,sourceMode:el("sourceMode").value};
}
function setMode(selected) {
  mode = selected;
  for (const button of queryAll("[data-mode]")) button.setAttribute("aria-pressed",String(button.dataset.mode === mode));
  updateLauncher();
}

function updateLauncher() {
  if (!studioState) return;
  const empty = mode === "channels" && studioState.channels.length === 0;
  el("search-hint").textContent=mode==="channels"?"Поиск по сохранённым каналам.":"Тематические источники Twitch и YouTube.";
  const active=studioState.jobs.some(j=>["queued","running"].includes(j.status));
  el("run").disabled=changing||active;
  el("run").textContent=active?"Задание принято":empty?"Выбрать канал":"Начать монтаж";
  const online = studioState.worker?.online;
  const lastSeen = formatTime(studioState.worker?.lastSeen);
  const offlineHint = (lastSeen ? "Последняя связь: " + lastSeen + ". " : "") + "Задание сохранено в облаке. Его заберёт первый доступный монтажный компьютер.";
  el("run-note").textContent = empty
    ? "Добавьте первый канал или переключитесь на популярные моменты."
    : online ? "Готовую нарезку можно будет посмотреть в разделе «Ролики»." : offlineHint;
}

function showState(raw) {
  const state = raw.state || raw;
  if (!Array.isArray(state.channels) || !Array.isArray(state.jobs) || !Array.isArray(state.clips))
    throw new Error("Не удалось прочитать данные кабинета. Обновите страницу.");
  studioState = state;
  if (!dirtyMode) {
    const savedMode = state.mode === "trending" || !state.channels.length ? "trending" : "channels";
    setMode(savedMode);
  }
  for(const [id,name] of [["voice","voiceMode"],["focus","focus"],["sourceMode","sourceMode"],["game","game"],["fontStyle","fontStyle"]]){
    const value=state[name]==="narrated"?"dub_male":state[name];if(value && !dirtyMode)el(id).value=value;
  }
  el("auto").setAttribute("aria-checked",String(!!state.autoEnabled));
  el("schedule").textContent = state.autoEnabled ? "Каждые 8 часов. Следующий поиск "+formatTime(state.nextRunAt) : "Выключен. Монтаж запускается кнопкой.";
  el("selection").textContent=[el("game"),el("focus"),el("sourceMode"),el("voice")].map(v=>v.selectedOptions[0]?.textContent).filter(Boolean).join(" / ");
  const newest=recent(state.clips)[0];el("latest").hidden=!newest;
  if(newest)el("latest-title").textContent=newest.title;
  const styleNames={gta:"В стиле GTA",sport:"Спортивная",neutral:"Нейтральная"};
  el("game-fonts").replaceChildren(...Object.entries(state.fontRules||{}).map(([game,style])=>node("p",game+": "+styleNames[style])));
  renderConnections();
  const worker = state.worker || {};
  const badge = el("worker");
  badge.classList.toggle("online", worker.online === true);
  badge.textContent = worker.online === true ? "Монтаж на связи" : "Монтаж вне сети";
  const last = formatTime(worker.lastSeen);
  badge.title = last ? "Последняя связь: " + last : "Монтажный компьютер ещё не подключался";
  el("channel-count").textContent = state.channels.length;
  el("clip-count").textContent = state.clips.length;
  renderChannels();
  renderJobs();
  if (!el("clips").hidden) renderClips();
  updateLauncher();
  el("startup").hidden = el("problem").hidden = el("landing").hidden = true;
  el("studio").hidden = false;
}

async function refresh(notify = false) {
  const sequence = ++refreshNumber;
  try {
    const data = await request("state");
    if (sequence !== refreshNumber) return;
    authLost = false;
    showState(data);
    if (notify) toast("Данные обновлены");
  } catch (error) {
    if (sequence !== refreshNumber || authLost) return;
    if (!studioState) showProblem(formatError(error));
    else if (notify) toast(formatError(error), true);
    else {
      el("worker").textContent = "Связь потеряна";
      el("worker").classList.remove("online");
      el("worker").title = "Показаны сведения последнего успешного обновления";
    }
  }
}

async function change(action, data, success, onSuccess) {
  if (changing) return;
  changing = true;
  const controls = queryAll("#studio button, #studio select, #studio input").filter((button) => !button.dataset.view);
  controls.forEach((button) => {button.disabled = true;});
  try {
    const response=await request(action,data);
    if (onSuccess) onSuccess(response);
    ++refreshNumber;
    showState(response);
    if (!authLost) toast(success);
  } catch (error) {
    if (!authLost) {toast(formatError(error),true); if(studioState) showState(studioState);}
  } finally {
    changing = false;
    controls.forEach((button) => {button.disabled = false;});
    updateLauncher();
  }
}

function renderJobs() {
  const jobs = recent(studioState.jobs).slice(0,12);
  const fingerprint = JSON.stringify(jobs);
  if (jobFingerprint === fingerprint) return;
  jobFingerprint = fingerprint;
  const list = el("jobs");
  list.replaceChildren();
  if (!jobs.length) {list.append(node("p","Здесь появится ход поиска и монтажа.","empty")); return;}
  for (const job of jobs) {
    const row = node("article",null,"item");
    const head = node("div",null,"row-head");
    const title = job.mode === "trending" ? "Поиск по каталогу" : job.mode === "channels" ? "Поиск по каналам" : "Поиск и монтаж";
    head.append(node("h3",title),node("span",statusNames[job.status] || "В обработке","pill" + (job.status === "done" ? " good" : job.status === "failed" ? " warn" : "")));
    row.append(head);
    if (job.message) row.append(node("p",job.message, "meta" + (job.status === "failed" ? " error" : "")));
    const time = formatTime(job.createdAt);
    if (time) row.append(node("p",time,"meta"));
    if(job.status==="failed" && !studioState.jobs.some(j=>j.status==="running"||j.status==="queued")){
      const retry=node("button","Повторить монтаж","text-button");
      retry.onclick=()=>change("retryJob",{id:job.id},"Задание возвращено в очередь");
      row.append(retry);
    }
    list.append(row);
  }
}

function renderChannels() {
  const channels = studioState.channels;
  const fingerprint = JSON.stringify([channels, confirmRemoval]);
  if (channelFingerprint === fingerprint) return;
  channelFingerprint = fingerprint;
  const list = el("channel-list");
  list.replaceChildren();
  if (!channels.length) {list.append(node("p","Список пока пуст. Добавьте канал по имени.","empty")); return;}
  for (const channel of channels) {
    const item = node("article",null,"item");
    const row = node("div",null,"channel-row");
    const youtube = channel.platform === "youtube";
    const platformName = youtube ? "YouTube" : "Twitch";
    const icon = node("span",youtube ? "Y" : "T","platform" + (youtube ? " yt" : ""));
    icon.setAttribute("aria-hidden","true");
    const info = node("div");
    info.append(node("h3",channel.handle),node("p",platformName,"meta"));
    const remove = node("button","Убрать","text-button remove");
    remove.type = "button";
    remove.setAttribute("aria-label","Убрать канал " + channel.handle);
    remove.onclick = () => {confirmRemoval = channel.id; renderChannels();};
    row.append(icon,info,remove);item.append(row);
    if (confirmRemoval === channel.id) {
      const confirm = node("div",null,"confirm");
      const ok = node("button","Убрать","outline");
      const cancel = node("button","Оставить","ghost");
      ok.onclick = () => change("remove",{id:channel.id},"Канал удалён",() => {confirmRemoval = "";});
      cancel.onclick = () => {confirmRemoval = ""; renderChannels();};
      confirm.append(node("p","Убрать этот канал из поиска?"),ok,cancel);
      item.append(confirm);
    }
    list.append(item);
  }
}

function renderClips() {
  if (!studioState) return;
  const clips = recent(studioState.clips);
  // Keep playback in place when polling returns an unchanged clip.
  const stable = JSON.stringify([studioState.destinations,studioState.publications,clips.map(c=>c.nodulReview)])+JSON.stringify(clips.map((clip) => [clip.id,clip.title,clip.status,clip.source,clip.createdAt,Boolean(clip.videoUrl),clip.telegramUrl,clip.sourceUrl,clip.voiceMode,clip.duration]));
  const list = el("clip-list");
  if (clipFingerprint === stable) {
    for (const player of list.querySelectorAll("video")) {
      const clip = clips.find((entry) => String(entry.id) === player.dataset.clipId);
      if (player.error && clip?.videoUrl) {
        const url = mediaUrl(clip.videoUrl);
        if (url && player.src !== url) player.src = url;
      }
    }
    return;
  }
  clipFingerprint = stable;
  list.replaceChildren();
  if (!clips.length) {list.append(node("p","Готовые ролики появятся после первого успешного монтажа.","empty")); return;}
  for (const clip of clips) {
    const card = node("article",null,"clip-card");
    const head = node("div",null,"row-head");
    const status = clip.status || "pending";
    head.append(node("h3",clip.title || "Новая нарезка"),node("span",reviewNames[status] || reviewNames.pending,"pill" + (status === "approved" ? " good" : status === "rejected" ? " warn" : "")));
    card.append(head);
    const detail = [typeof clip.source === "string" ? clip.source : "",formatTime(clip.createdAt)].filter(Boolean).join(" / ");
    if (detail) card.append(node("p",detail,"meta"));
    const length = Number(clip.duration);
    const audio = clip.voiceMode === "original" ? "Живой звук стрима" : clip.voiceMode === "narrated" ? "Русская подводка" : clip.voiceMode === "dub_female" ? "Женский дубляж" : clip.voiceMode === "dub_male" ? "Мужской дубляж" : "";
    const tech = [Number.isFinite(length) && length > 0 ? Math.round(length) + " с" : "",audio].filter(Boolean).join(" / ");
    if (tech) card.append(node("p",tech,"meta"));
    const url = mediaUrl(clip.videoUrl);
    if (url) {
      const video = node("video");
      video.controls = true; video.playsInline = true; video.preload = "none"; video.src = url;
      video.dataset.clipId = String(clip.id);
      video.setAttribute("aria-label",clip.title || "Готовый ролик");
      card.append(video);
    }
    const links = node("div",null,"clip-links");
    const telegram = chatLink(clip.telegramUrl);
    if (telegram) {
      const link = node("a","Открыть в Telegram","link-button");
      link.href = telegram;
      links.append(link);
    }
    const origin = sourceLink(clip.sourceUrl);
    if (origin) {
      const link = node("a","Исходная запись","link-button");
      link.target = "_blank"; link.rel = "noopener noreferrer"; link.href = origin;
      links.append(link);
    }
    if (links.childElementCount) card.append(links);
    const actions = node("div",null,"clip-actions");
    for (const [value,text] of [["approved","Одобрить"],["rejected","Отклонить"]]) {
      const button = node("button",text,"outline");
      button.setAttribute("aria-pressed",String(status === value));
      button.onclick = () => {if (status !== value) change("review",{id:clip.id,decision:value},"Решение сохранено");};
      actions.append(button);
    }
    card.append(actions);
    const qc=clip.nodulReview?.note;
    if(qc)card.append(node("p",qc,"hint"));
    if(!qc && studioState.nodul?.review){
      const check=node("button","Проверить в Nodul","text-button");
      check.onclick=()=>change("recheck",{id:clip.id},"Запрос на проверку принят");card.append(check);
    }
    if(clip.coverage?.complete)card.append(node("p","Поиск охватил весь архив.","hint"));
    if(clip.scenes?.length)card.append(node("p","Сцен в монтаже: "+clip.scenes.length,"hint"));
    if(status==="approved")for(const dest of studioState.destinations||[]){
      const publication=(studioState.publications||[]).find(v=>v.clipId===clip.id&&v.destId===dest.id);
      const names={queued:"В очереди на публикацию",sending:"Отправляется",processing:"Площадка обрабатывает",sent:"Опубликовано",failed:"Ошибка",uncertain:"Проверьте площадку",cancelled:"Отменено"};
      if(publication){card.append(node("p",dest.label+": "+(names[publication.status]||publication.status)+(publication.detail?". "+publication.detail:""),"hint"));continue;}
      const publish=node("button","Опубликовать в "+dest.label,"outline");
      publish.onclick=()=>change("publish",{id:clip.id,destination:dest.id},"Отправлено в очередь публикации");
      card.append(publish);
    }
    list.append(card);
  }
}

for (const button of queryAll("[data-view]")) button.onclick = () => switchView(button.dataset.view);
for (const button of queryAll("[data-mode]")) button.onclick = () => {dirtyMode = true; setMode(button.dataset.mode); savePrefs();};
for (const button of queryAll("[data-platform]")) button.onclick = () => {
  platform = button.dataset.platform;
  for (const item of queryAll("[data-platform]")) item.setAttribute("aria-pressed",String(item === button));
  el("handle-label").textContent = platform === "youtube" ? "Имя YouTube-канала" : "Имя Twitch-канала";
  el("handle").placeholder = platform === "youtube" ? "@имяканала" : "Имя канала";
};
el("channel-form").onsubmit = (event) => {
  event.preventDefault();
  const handle = el("handle").value.trim();
  if (!handle) return;
  change("add",{handle,platform},"Канал добавлен",() => {el("handle").value = "";});
};
el("run").onclick = () => {
  if (mode === "channels" && !studioState.channels.length) {switchView("channels");el("handle").focus();return;}
  change("run",settings(),"Задание добавлено",()=>{dirtyMode=false;});
};
function savePrefs(){dirtyMode=true;change("settings",settings(),"Настройки сохранены",()=>{dirtyMode=false;});}
for(const id of ["focus","voice","fontStyle","sourceMode","game"])el(id).onchange=savePrefs;
el("auto").onclick=()=>change("schedule",{...settings(),enabled:!studioState.autoEnabled},"Расписание обновлено");
el("refresh").onclick = () => refresh(true);
el("retry").onclick = () => refresh(true);

function renderConnections(){
  const list=el("destinations");list.replaceChildren();
  if(!studioState.destinations?.length)list.append(node("p","Готовые ролики приходят в личный чат. Для публикации можно подключить канал.","hint"));
  for(const dest of studioState.destinations||[]){
    const box=node("div",null,"connection"),title=node("h3",dest.label);box.append(title,node("p",dest.platform,"meta"));
    const label=node("label",null,"check-label"),auto=node("input");auto.type="checkbox";auto.checked=dest.automatic;
    auto.onchange=()=>change("publishPolicy",{id:dest.id,automatic:auto.checked},"Порядок публикации сохранён");
    label.append(auto,document.createTextNode("Публиковать после одобрения"));box.append(label);
    const off=node("button","Отключить","text-button");off.onclick=()=>change("disconnect",{id:dest.id},"Площадка отключена");
    box.append(off);list.append(box);
  }
  const devices=el("devices");devices.replaceChildren();
  for(const device of studioState.devices||[]){const row=node("div",null,"connection"),off=node("button","Отключить","text-button");
    const relay=node("button",device.relay?"Nodul подключён":"Подключить Nodul","text-button");
    relay.setAttribute("aria-pressed",String(device.relay===true));
    relay.onclick=()=>change("deviceRelay",{id:device.id,enabled:!device.relay},"Связь с Nodul обновлена");
    off.onclick=()=>change("unlinkDevice",{id:device.id},"Компьютер отключён");row.append(node("span",device.label),relay,off);devices.append(row);}
  const n=studioState.nodul||{};el("nodul-status").textContent="Редактор: "+(n.editor?"подключён":"ожидает подключения")+". Проверка готового ролика: "+(n.review?"подключена.":"ожидает подключения.");
  for(const event of (n.events||[]).slice(0,2)){
    const name=event.event==="clip.ready"?"Проверка ролика":"Монтажный бриф";
    const state=event.resultAt?"результат сохранён":event.receivedAt?"сценарий принял событие":event.attempts?"ожидается ответ":"в очереди";
    el("nodul-status").append(document.createElement("br"),document.createTextNode(name+": "+state+"."));
  }
  el("yt-credentials").hidden=!!studioState.googleConfigured;
  el("yt-hint").textContent=studioState.googleConfigured?"Откроется вход Google.":"При регистрации веб-приложения Google укажите адрес возврата "+location.origin+"/api/oauth/google";
}
el("font-form").onsubmit=e=>{e.preventDefault();change("fontRule",{name:el("font-game").value,style:el("rule-style").value},"Правило шрифта сохранено",()=>{el("font-game").value="";});};
el("provider").onchange=()=>{const v=el("provider").value;el("tg-fields").hidden=v!=="telegram";el("yt-fields").hidden=v!=="youtube";el("ig-fields").hidden=v!=="instagram";};
el("output-form").onsubmit=e=>{
  e.preventDefault();const provider=el("provider").value;
  const data=provider==="telegram"?{channel:el("tg-channel").value}:provider==="instagram"?{token:el("ig-token").value}:{clientId:el("google-id").value,clientSecret:el("google-secret").value};
  change("connect",{provider,...data},provider==="youtube"?"Продолжите в Google":"Площадка подключена",res=>{
    for(const id of ["ig-token","google-secret","tg-channel"])el(id).value="";
    if(res.authorizeUrl){const url=new URL(res.authorizeUrl);if(url.protocol==="https:"&&url.hostname==="accounts.google.com"){if(window.Telegram?.WebApp?.openLink)window.Telegram.WebApp.openLink(url.href);else location.assign(url.href);}}
  });
};
el("latest").onclick=()=>switchView("clips");
el("pair").onclick=()=>change("pair",{},"Код действует 10 минут",res=>{el("pair-code").textContent=res.pairCode.match(/.{1,4}/g).join(" ");setTimeout(()=>{el("pair-code").textContent="";},600000);});
async function loadCatalog(){
  const list=el("catalog");
  try{const response=await fetch("/catalog.json");if(!response.ok)throw Error();const rows=await response.json();
    for(const entry of rows){const href=sourceLink(entry.archiveUrl);if(!href)continue;
      const link=node("a",null,"catalog-row");link.href=href;link.target="_blank";link.rel="noopener noreferrer";
      link.append(node("strong",entry.name),node("span",entry.platform==="twitch"?"Twitch":"YouTube","meta"));list.append(link);}
  }catch{list.append(node("p","Каталог временно недоступен.","hint"));}
}
loadCatalog();
const pageData = new URLSearchParams(window.location.hash.slice(1)).get("tgWebAppData");
function openStudio() {
  const tg = window.Telegram?.WebApp;
  if (tg) {
    try {tg.ready();tg.expand();} catch {}
    try {tg.setHeaderColor(brandColor);tg.setBackgroundColor(brandColor);} catch {}
  }
  const signed = tg?.initData || pageData;
  if (booted) return;
  if (!signed) {el("startup").hidden = true; el("landing").hidden = false; return;}
  booted = true;
  initData = signed;
  el("landing").hidden = true;
  el("startup").hidden = false;
  refresh();
}
openStudio();
document.querySelector('script[src*="telegram.org/js/"]')?.addEventListener("load", openStudio);
document.addEventListener("visibilitychange",() => {if (!document.hidden && booted && !authLost && !changing) refresh();});
setInterval(() => {if (!document.hidden && booted && !authLost && !changing) refresh();},12500);
