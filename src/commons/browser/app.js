"use strict";

const get = (id) => document.getElementById(id);
const transcript = get("transcript");
const input = get("message");
const connection = get("connection");
const progress = get("progress");
const timestamp = new Intl.DateTimeFormat("ja-JP", {
  timeZone: "Asia/Tokyo", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
const operations = {
  "library.search": "書庫を検索",
  "library.read": "資料を確認",
  "calc.spectrum": "周波数を解析",
  "calc.arithmetic": "数値を計算",
  "calc.affine": "一次式を計算",
  "notebook.append": "ノートに保存",
  "notebook.read": "ノートを確認",
};
const noteKinds = { fact: "記録", hypothesis: "仮説", correction: "訂正" };
const rendered = new Set();
const signatures = new Map();
let state = null;
let connected = false;
let posting = false;
let pending = null;
let refreshInProgress = null;
let clientError = "";
let closed = false;
let recordingLoaded = false;

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function whenChanged(key, value, render) {
  if (signatures.get(key) !== value) {
    signatures.set(key, value);
    render();
  }
}

function sourceEvent(source) {
  return state.events.find((event) => event.event_id === source)
    || state.events.find((event) => event.data.request?.operation === "library.read" && event.source_ids.includes(source));
}

function sourceLink(source, label, className = "source") {
  const target = sourceEvent(source);
  if (!target) return element("span", className, label);
  const anchor = element("a", className, label);
  anchor.href = "#event-" + target.event_id;
  anchor.addEventListener("click", (event) => {
    event.preventDefault();
    const item = get("event-" + target.event_id);
    if (!item) return;
    if (item.tagName === "DETAILS") item.open = true;
    item.scrollIntoView({ block: "nearest" });
    item.focus({ preventScroll: true });
    item.classList.remove("source-target");
    requestAnimationFrame(() => item.classList.add("source-target"));
  });
  return anchor;
}

function sources(ids) {
  const list = element("div", "sources");
  for (const id of ids) {
    const event = sourceEvent(id);
    const operation = event?.data.request?.operation;
    let label = id;
    if (operation === "library.read") {
      const { title, page } = event.data.result;
      label = `${title} p.${page}`;
    } else if (operation === "calc.spectrum") {
      label = "周波数解析の結果";
    }
    const reference = sourceLink(id, label);
    reference.title = id;
    list.append(reference);
  }
  return list;
}

function chatEvent(event) {
  const human = event.kind === "observation";
  const row = element("article", human ? "entry human" : "entry");
  if (!human && event.role !== "X") {
    const icon = element("span", "persona-icon small", "澪");
    icon.setAttribute("aria-hidden", "true");
    row.append(icon);
  }
  const body = element("div", "entry-body");
  const label = element("div", "entry-label", human ? "あなた" : event.role === "X" ? "作業室" : "澪");
  const time = element("time", "", timestamp.format(new Date(event.recorded_at)));
  time.dateTime = event.recorded_at;
  label.append(time);
  if (event.kind === "question") label.append(element("span", "entry-tag", "確認したいこと"));
  body.append(label, element("div", "bubble", event.data.text));
  row.append(body);
  return row;
}

function toolDetail(operation, result) {
  if (result.error) return result.error;
  switch (operation) {
    case "library.search":
      return result.matches.map((match) => `${match.title}（${match.edition}）`).join("\n") || "一致する資料はありません。";
    case "library.read":
      return `${result.title} p.${result.page}\n${result.text}`;
    case "calc.spectrum":
      return `サンプリング周波数 ${result.fs_hz} Hz、${result.window} 窓、${result.samples} サンプル\n`
        + result.peaks.map((peak) => `${peak.frequency_hz} Hz　振幅 ${peak.amplitude}`).join("\n");
    case "calc.arithmetic":
    case "calc.affine":
      return `${result.value} ${result.unit}`;
    case "notebook.append":
      return `ノート ${result.note_id} を保存しました。`;
    case "notebook.read":
      return result.notes.map((note) => note.text).join("\n\n") || "保存済みのノートはありません。";
    default:
      return "道具の処理が完了しました。";
  }
}

function toolEvent(event) {
  const { request, result } = event.data;
  const detail = element("details", "tool-entry");
  const status = event.status === "committed" ? "" : "（未完了）";
  detail.append(element("summary", "", (operations[request.operation] || "道具を実行") + status));
  detail.append(element("p", "", toolDetail(request.operation, result)));
  if (event.source_ids.length) {
    const list = element("div", "sources");
    for (const id of event.source_ids) list.append(element("span", "source", id));
    detail.append(list);
  }
  return detail;
}

function renderTranscript() {
  const follow = !rendered.size || transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight < 150;
  for (const event of state.events) {
    if (rendered.has(event.event_id)) continue;
    const node = event.kind === "tool_result" ? toolEvent(event)
      : event.kind === "stopped" ? element("p", "stopped", event.data.text) : chatEvent(event);
    node.id = "event-" + event.event_id;
    node.tabIndex = -1;
    transcript.append(node);
    rendered.add(event.event_id);
  }
  if (follow) transcript.scrollTop = transcript.scrollHeight;
}

function renderDesk() {
  const completed = state.events.filter((event) => event.kind === "tool_result" && event.status === "committed");
  const reports = completed.filter((event) => event.data.request.operation === "library.read");
  whenChanged("references", reports.map((event) => event.event_id).join(), () => {
    const refs = get("references");
    refs.replaceChildren();
    for (const event of new Map(reports.map((event) => [event.source_ids[0], event])).values()) {
      const { title, page } = event.data.result;
      refs.append(sourceLink(event.event_id, `${title} p.${page}`, "reference"));
    }
  });
  const analysis = completed.findLast((event) => event.data.request.operation === "calc.spectrum");
  whenChanged("spectrum", analysis?.event_id || "", () => {
    const card = get("spectrum");
    card.replaceChildren();
    card.hidden = !analysis;
    if (!analysis) return;
    const result = analysis.data.result;
    const peaks = element("div", "peaks");
    for (const item of result.peaks) {
      const peak = element("span", "", item.frequency_hz);
      peak.append(element("small", "", " Hz"));
      peaks.append(peak);
    }
    card.append(element("h3", "", "録音Aの主なピーク"),
      result.peaks.length ? peaks : element("p", "muted", "目立つピークは検出されませんでした。"),
      element("p", "", `${result.window} 窓 · ${result.samples} サンプル · 刻み ${result.resolution_hz} Hz`),
      sourceLink(analysis.event_id, "解析の条件と出典", "reference"));
  });
  const promise = state.commitment;
  whenChanged("commitment", promise?.event_id || "", () => {
    const box = get("commitment");
    box.replaceChildren(promise ? element("p", "", promise.data.text)
      : element("p", "muted", "「次は〜する約束にしよう」と、澪に伝えられます。"));
    if (promise) box.append(sources(promise.source_ids));
  });
  whenChanged("notes", state.notes.map((note) => note.note_id).join(), () => {
    const box = get("notes");
    box.replaceChildren();
    if (!state.notes.length) {
      box.append(element("p", "muted", "「条件と結果をノートに残して」と頼むと、ここで確認できます。"));
    }
    for (const [index, note] of state.notes.entries()) {
      const details = element("details", "note");
      details.open = index === 0;
      const summary = element("summary");
      summary.append(element("span", "note-kind", noteKinds[note.kind] || "ノート"),
        element("span", "note-title", note.text.split("\n")[0]));
      const content = element("div", "note-content");
      content.append(element("p", "", note.text), sources(note.sources));
      details.append(summary, content);
      box.append(details);
    }
  });
}

function renderProfile() {
  const task = state.profile === "task";
  const tools = task || ["D3", "D4"].includes(state.stage);
  document.querySelector(".workspace").classList.toggle("chat-only", !tools);
  document.querySelector(".hero").classList.toggle("chat-only", !task);
  document.querySelector(".desk").hidden = !tools;
  get("work-title").textContent = task ? "録音の作業室" : "澪との会話";
  get("room-caption").textContent = task ? "録音Aを調べて、測定条件と結果を作業ノートに残しましょう。"
    : "気になることや、今日あったことから話せます。";
  get("room-mode").textContent = task ? "録音の共同調査" : tools ? "自由会話・道具あり" : "自由会話";
  get("recording-preview").hidden = !task;
  if (task && !recordingLoaded) {
    recordingLoaded = true;
    drawWaveform().catch(() => {});
  }
}

function updateControls() {
  const working = ["loading", "thinking"].includes(state?.status);
  const phase = state?.task?.phase;
  const available = connected && !closed && !posting && !working;
  connection.querySelector("b").textContent = closed ? "作業室を終了しました" : connected
    ? (state.model_ready ? "ローカルモデル接続済み" : "このPCの作業室")
    : "作業室に未接続";
  connection.toggleAttribute("data-offline", !connected);
  progress.hidden = !working;
  progress.querySelector("span").textContent = state?.status === "loading"
    ? "ローカルモデルを準備しています" : "澪が応答を準備しています";
  const problem = closed ? "再開するには Start-COMMONS.cmd を開いてください。"
    : clientError || state?.error || (!connected ? "作業室に接続できません。再接続を待っています。" : "");
  if (get("error").textContent !== problem) get("error").textContent = problem;
  get("error").hidden = !problem;
  get("resume").hidden = !available || phase !== "ready";
  get("close-room").disabled = !available;
  const question = state?.events.findLast((event) => event.kind === "question");
  get("show-card").hidden = !available || phase !== "waiting"
    || !/測定条件|サンプリング|標本化|サンプルレート|\bfs\b/i.test(question?.data.text || "");
  get("suggestions").hidden = !connected || state?.profile !== "task" || Boolean(state?.task);
  input.placeholder = phase === "waiting" ? "澪の確認に答える" : "澪に話しかける";
  get("send").disabled = !available || phase === "ready" || !input.value.trim();
  get("saved").textContent = working || state?.task ? "会話とノートは自動保存" : "会話とノートをこのPCに保存";
}

function acceptDraft(sent) {
  if (sent && input.value.trim() === sent.text) input.value = "";
  if (sent === pending) pending = null;
}

function refresh() {
  if (closed) return Promise.resolve();
  if (refreshInProgress) return refreshInProgress;
  refreshInProgress = (async () => {
    try {
      const response = await fetch("/api/state", { cache: "no-store" });
      if (!response.ok) throw new Error("作業室を読み込めませんでした。");
      const updated = await response.json();
      if (closed) return;
      state = updated;
      connected = true;
      if (pending && state.events.some((event) => event.request_id === pending.request_id)) {
        acceptDraft(pending);
        clientError = "";
      }
      renderTranscript();
      whenChanged("profile", state.profile + "/" + state.stage, renderProfile);
      renderDesk();
    } catch {
      connected = false;
    } finally {
      refreshInProgress = null;
      updateControls();
    }
  })();
  return refreshInProgress;
}

async function poll() {
  await refresh();
  if (!closed) window.setTimeout(poll, state?.status !== "idle" ? 650 : 2100);
}

async function post(path, data, draft) {
  posting = true;
  clientError = "";
  updateControls();
  try {
    const response = await fetch(path, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
    });
    if (!response.ok) {
      const problem = await response.json();
      clientError = problem.error;
      if (draft === pending) pending = null;
    } else if (path === "/api/close") {
      closed = true;
      connected = false;
    } else if (draft) {
      acceptDraft(draft);
      transcript.scrollTop = transcript.scrollHeight;
    }
  } catch {
    clientError = "送信を確認できませんでした。接続が戻ったら、会話の表示を確認してください。";
  } finally {
    await refresh();
    posting = false;
    updateControls();
    if (!closed) input.focus();
  }
}

get("composer").addEventListener("submit", (event) => {
  event.preventDefault();
  if (get("send").disabled || !state) return;
  const text = input.value.trim();
  if (!pending || pending.text !== text) {
    pending = { text, request_id: crypto.randomUUID(), after: state.revision };
  }
  post("/api/messages", pending, pending);
});
get("resume").addEventListener("click", () => post("/api/continue", { after: state.revision }));
get("close-room").addEventListener("click", () => post("/api/close", {}));
input.addEventListener("input", updateControls);
input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    if (!get("send").disabled) get("composer").requestSubmit();
  }
});
for (const button of document.querySelectorAll("[data-draft]")) {
  button.addEventListener("click", () => {
    const draft = button.dataset.draft;
    const existing = input.value.trimEnd();
    if (!existing.includes(draft)) {
      input.value = input.maxLength < existing.length + draft.length + 1
        ? existing : [existing, draft].filter(Boolean).join("\n");
    }
    input.focus();
    input.scrollIntoView({ block: "nearest" });
    updateControls();
  });
}
get("show-card").addEventListener("click", () => {
  const card = get("measurement-card");
  card.open = true;
  const label = card.querySelector("summary");
  label.scrollIntoView({ block: "nearest" });
  label.focus();
});

async function drawWaveform() {
  const response = await fetch("/api/recording");
  if (!response.ok) return;
  const { samples } = await response.json();
  const canvas = get("waveform");
  const plot = canvas.getContext("2d");
  const { width, height } = canvas;
  const scale = Math.max(...samples.map(Math.abs));
  plot.strokeStyle = "#cbe797";
  plot.lineWidth = 2.9;
  plot.lineJoin = "round";
  plot.beginPath();
  samples.forEach((sample, index) => {
    const x = 7 + index * (width - 14) / (samples.length - 1);
    const y = height * (0.5 - 0.36 * sample / scale);
    if (index === 0) plot.moveTo(x, y);
    else plot.lineTo(x, y);
  });
  plot.stroke();
}

poll();
