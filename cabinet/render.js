"use strict";

const renderForm = document.getElementById("render-form");
const renderHelp = document.getElementById("render-help");
const serverGuide = document.getElementById("server-guide");
const inputFile = document.getElementById("footage");
const startField = document.getElementById("start");
const endField = document.getElementById("end");
const renderButton = document.getElementById("render-button");
const resultVideo = document.getElementById("result-video");
const output = document.getElementById("render-output");
const download = document.getElementById("download-clip");
const renderStatus = document.getElementById("render-status");
let clipUrl = "";
let currentRenderKey = null;

async function checkRenderer() {
  if (location.protocol === "file:") {
    serverGuide.hidden = false;
    return;
  }
  if (!["127.0.0.1", "localhost", "[::1]"].includes(location.hostname)) return;
  try {
    const response = await fetch("/api/status", { cache: "no-store" });
    if (!response.ok) throw new Error();
    const status = await response.json();
    if (status.application !== "content-factory" || !status.renderAvailable) throw new Error();
    renderForm.hidden = false;
    renderHelp.textContent = "Монтаж на этом компьютере. Файл до 1 ГиБ, длительность фрагмента до 3 минут.";
  } catch {
    renderHelp.textContent = "Сервис монтажа или FFmpeg недоступен.";
    serverGuide.hidden = false;
  }
}

function setRenderMessage(message, isError = false) {
  renderStatus.hidden = false;
  renderStatus.textContent = message;
  renderStatus.dataset.error = String(isError);
}

function clearOutput() {
  if (!clipUrl) return;
  resultVideo.pause();
  resultVideo.removeAttribute("src");
  resultVideo.load();
  download.removeAttribute("href");
  output.hidden = true;
  URL.revokeObjectURL(clipUrl);
  clipUrl = "";
  currentRenderKey = null;
}

function displayRenderDecision(value) {
  const badge = document.getElementById("render-decision");
  badge.textContent = decisionLabels[value];
  badge.dataset.state = value;
  document.getElementById("result-approve").setAttribute("aria-pressed", String(value === "approved"));
  document.getElementById("result-decline").setAttribute("aria-pressed", String(value === "declined"));
}

function decideCurrent(value) {
  if (!currentRenderKey) return;
  reviewRender(currentRenderKey, value);
  displayRenderDecision(value);
}
document.getElementById("result-approve").addEventListener("click", () => decideCurrent("approved"));
document.getElementById("result-decline").addEventListener("click", () => decideCurrent("declined"));

renderForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const file = inputFile.files[0];
  const start = startField.valueAsNumber;
  const end = endField.valueAsNumber;
  if (!file) return;
  if (file.size > 1024 ** 3 || !file.size) {
    setRenderMessage("Нужен непустой видеофайл размером до 1 ГиБ.", true);
    return;
  }
  if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || end <= start || end - start > 180) {
    setRenderMessage("Конец должен быть позже начала. Длительность фрагмента до 180 секунд.", true);
    return;
  }
  const query = new URLSearchParams({ start: String(start), end: String(end) });
  renderButton.disabled = true;
  renderForm.setAttribute("aria-busy", "true");
  setRenderMessage("Идёт монтаж. Оставь кабинет открытым.");
  try {
    const response = await fetch("/api/render?" + query, {
      method: "POST",
      headers: { "Content-Type": file.type || "application/octet-stream" },
      body: file,
    });
    if (!response.ok) {
      const problem = await response.json().catch(() => null);
      throw new Error(problem?.error || "Не удалось смонтировать файл. Проверь формат записи и таймкоды.");
    }
    const blob = await response.blob();
    if (!blob.size || !blob.type.startsWith("video/mp4")) {
      throw new Error("Сервис вернул файл неизвестного формата.");
    }
    clearOutput();
    clipUrl = URL.createObjectURL(blob);
    resultVideo.src = clipUrl;
    download.href = clipUrl;
    currentRenderKey = registerRender();
    displayRenderDecision("pending");
    output.hidden = false;
    setRenderMessage("Готово. Фрагмент можно посмотреть и скачать.");
  } catch (error) {
    setRenderMessage(error instanceof TypeError ? "Связь с локальным сервисом прервалась." : error.message, true);
  } finally {
    renderForm.removeAttribute("aria-busy");
    renderButton.disabled = false;
  }
});

checkRenderer();
