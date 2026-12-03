"use strict";

const queuePrefix = "content-factory:v1:source:";
const renderPrefix = "content-factory:v1:render:";
const decisionKey = "content-factory:v1:demo-decision";
const decisionLabels = {
  pending: "На проверке",
  approved: "Одобрен",
  declined: "Отклонён",
};
const sources = new Map();
const renders = new Map();
const byId = (id) => document.getElementById(id);
let decision = "pending";
let storageEnabled = true;

function showNotice(message) {
  byId("notice").textContent = message;
  byId("notice").hidden = false;
}

function readState() {
  const storedSources = new Map();
  const storedRenders = new Map();
  try {
    const storedDecision = localStorage.getItem(decisionKey);
    for (let index = 0; index < localStorage.length; index += 1) {
      const key = localStorage.key(index);
      if (!key || !(key.startsWith(queuePrefix) || key.startsWith(renderPrefix))) continue;
      try {
        const item = JSON.parse(localStorage.getItem(key));
        if (!item || !Number.isFinite(item.time)) continue;
        if (key.startsWith(queuePrefix) && typeof item.text === "string") {
          storedSources.set(key, item);
        } else if (key.startsWith(renderPrefix) && Object.hasOwn(decisionLabels, item.decision)) {
          storedRenders.set(key, item);
        }
      } catch {
        showNotice("Одну сохранённую запись не удалось прочитать.");
      }
    }
    sources.clear();
    for (const [key, item] of storedSources) sources.set(key, item);
    renders.clear();
    for (const [key, item] of storedRenders) renders.set(key, item);
    decision = "pending";
    if (Object.hasOwn(decisionLabels, storedDecision)) {
      decision = storedDecision;
    } else if (storedDecision) {
      try {
        const saved = JSON.parse(storedDecision);
        if (saved && Object.hasOwn(decisionLabels, saved.value) && Number.isFinite(saved.time)) {
          decision = saved.value;
        }
      } catch {
        showNotice("Не удалось прочитать сохранённое решение по ролику.");
      }
    }
  } catch {
    storageEnabled = false;
    showNotice("Хранилище браузера недоступно. Изменения сохранятся только до закрытия страницы.");
  }
}

function save(key, value) {
  if (!storageEnabled) return;
  try {
    localStorage.setItem(key, value);
  } catch {
    storageEnabled = false;
    showNotice("Браузер не смог сохранить изменения. Они доступны до закрытия страницы.");
  }
}

function renderQueue() {
  const list = byId("queue");
  list.replaceChildren();
  const items = Array.from(sources.values()).sort((a, b) => b.time - a.time);
  for (const item of items) {
    const row = document.createElement("li");
    const text = document.createElement("p");
    text.className = "source-text";
    text.textContent = item.text;
    const status = document.createElement("p");
    status.className = "source-state";
    status.textContent = "Ожидает обработки";
    row.append(text, status);
    list.appendChild(row);
  }
  byId("empty").hidden = items.length !== 0;
  byId("count").textContent = String(items.length);
}

function renderDecision() {
  const badge = byId("decision");
  badge.textContent = decisionLabels[decision];
  badge.dataset.state = decision;
  byId("approve").setAttribute("aria-pressed", String(decision === "approved"));
  byId("decline").setAttribute("aria-pressed", String(decision === "declined"));
}

function setDecision(value) {
  if (decision === value) return;
  decision = value;
  save(decisionKey, value);
  renderDecision();
  renderDaily();
}

function renderDaily() {
  const now = new Date();
  const today = now.toDateString();
  const added = Array.from(sources.values()).filter((item) => new Date(item.time).toDateString() === today);
  const clips = Array.from(renders.values());
  const rendered = clips.filter((item) => new Date(item.time).toDateString() === today);
  const reviewed = clips.filter((item) => item.decision !== "pending" && new Date(item.decidedAt).toDateString() === today);
  byId("daily-date").textContent = now.toLocaleDateString("ru-RU", { day: "numeric", month: "long" });
  byId("daily-sources").textContent = String(added.length);
  byId("daily-renders").textContent = String(rendered.length);
  byId("daily-reviews").textContent = String(reviewed.length);
}

function registerRender() {
  const time = Date.now();
  const key = renderPrefix + time + ":" + Math.random().toString(36).slice(2);
  const item = { time, decision: "pending", decidedAt: null };
  renders.set(key, item);
  save(key, JSON.stringify(item));
  renderDaily();
  return key;
}

function reviewRender(key, value) {
  const item = renders.get(key);
  if (!item || item.decision === value) return;
  item.decision = value;
  item.decidedAt = Date.now();
  save(key, JSON.stringify(item));
  renderDaily();
}

function scheduleDailyRefresh() {
  renderDaily();
  const now = new Date();
  const midnight = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
  window.setTimeout(scheduleDailyRefresh, midnight.getTime() - now.getTime() + 50);
}

const input = byId("source");
input.addEventListener("input", () => input.setCustomValidity(""));
byId("source-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const text = input.value.trim();
  if (!text) {
    input.setCustomValidity("Добавь ссылку или описание стрима.");
    input.reportValidity();
    return;
  }
  const time = Date.now();
  const key = queuePrefix + time + ":" + Math.random().toString(36).slice(2);
  const item = { text, time };
  sources.set(key, item);
  save(key, JSON.stringify(item));
  renderQueue();
  renderDaily();
  input.value = "";
  byId("queue-status").textContent = "Заявка добавлена. В очереди: " + sources.size;
});
byId("approve").addEventListener("click", () => setDecision("approved"));
byId("decline").addEventListener("click", () => setDecision("declined"));
window.addEventListener("storage", (event) => {
  if (!storageEnabled) return;
  if (event.key && event.key !== decisionKey && !event.key.startsWith(queuePrefix) && !event.key.startsWith(renderPrefix)) return;
  readState();
  renderQueue();
  renderDecision();
  renderDaily();
});

const clip = byId("clip");
function updateVideo() {
  const failed = Boolean(clip.error);
  byId("video-error").hidden = !failed;
  byId("approve").disabled = failed;
  byId("decline").disabled = failed;
  if (!failed && Number.isFinite(clip.duration)) {
    const seconds = Math.floor(clip.duration);
    const duration = Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
    byId("clip-spec").textContent = "MP4 / 9:16 / " + duration;
  }
}
clip.addEventListener("loadedmetadata", updateVideo);
clip.addEventListener("error", updateVideo);

readState();
renderQueue();
renderDecision();
scheduleDailyRefresh();
window.addEventListener("focus", renderDaily);
updateVideo();
