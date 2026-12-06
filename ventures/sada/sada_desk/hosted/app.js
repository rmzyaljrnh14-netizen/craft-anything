"use strict";

const thread = document.getElementById("thread");
const promptBox = document.getElementById("prompt");
const send = document.getElementById("send");
const reset = document.getElementById("reset");
const statusEl = document.getElementById("status");
const profilesEl = document.getElementById("profiles");
const noteEl = document.getElementById("profile-note");

const MAX_TURNS = 12;
let messages = [];
let profile = "default";
let busy = false;

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text) node.textContent = text;
  return node;
}

function setStatus(text) {
  statusEl.textContent = text || "";
}

function paint(entry) {
  const item = el("li", "turn " + entry.role);
  item.append(el("span", "who", entry.role === "user" ? "أنت" : "المساعد"));
  item.append(el("p", "say", entry.content));
  if (entry.steering) {
    const s = entry.steering;
    const line = s.clean
      ? "لا آثار منمّطة في هذا الرد."
      : "بقيت آثار: " + Object.entries(s.residual).map(([k, v]) => k + " (" + v.length + ")").join("، ");
    item.append(el("p", "check", line));
  }
  if (entry.meta) item.append(el("p", "meta", entry.meta));
  thread.append(item);
  item.scrollIntoView({ block: "nearest" });
}

async function loadProfiles() {
  try {
    const res = await fetch("/api", { headers: { Accept: "application/json" } });
    if (!res.ok) throw new Error();
    const data = await res.json();
    profilesEl.replaceChildren();
    for (const p of data.profiles) {
      const id = "p-" + p.key;
      const wrap = el("span", "choice");
      const input = document.createElement("input");
      input.type = "radio";
      input.name = "profile";
      input.id = id;
      input.value = p.key;
      input.checked = p.key === profile;
      input.addEventListener("change", () => {
        profile = p.key;
        noteEl.textContent = p.brief + " " + (p.notes[0] || "");
        thread.replaceChildren();
        messages = [];
      });
      const label = document.createElement("label");
      label.htmlFor = id;
      label.textContent = p.title;
      wrap.append(input, label);
      profilesEl.append(wrap);
      if (p.key === profile) noteEl.textContent = p.brief + " " + (p.notes[0] || "");
    }
  } catch {
    noteEl.textContent = "تعذّر تحميل الملفات الشخصية؛ سيُستخدم الافتراضي.";
  }
}

async function sendTurn() {
  const text = promptBox.value.trim();
  if (!text || busy) return;
  if (messages.length >= MAX_TURNS * 2) {
    setStatus("بلغت حدّ هذه المحادثة. ابدأ من جديد.");
    return;
  }
  busy = true;
  send.disabled = true;
  setStatus("جارٍ الإرسال…");
  messages.push({ role: "user", content: text });
  paint({ role: "user", content: text });
  promptBox.value = "";

  try {
    const res = await fetch("/api", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile: profile, messages: messages })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      messages.pop();
      paint({ role: "assistant", content: "تعذّر إكمال الطلب: " + (data.error || res.status), meta: null });
      setStatus("");
      return;
    }
    messages.push({ role: "assistant", content: data.reply });
    const bits = [];
    bits.push(data.provider === "mock" ? "وضع تجريبي بلا مزوّد" : data.provider + " · " + data.model);
    if (data.elapsed_ms != null) bits.push((data.elapsed_ms / 1000).toFixed(1) + " ث");
    if (data.tokens && data.tokens.out) bits.push(data.tokens.out + " توكن خرج");
    if (data.safety_floor) bits.push("بقي حكم السلامة");
    paint({ role: "assistant", content: data.reply, steering: data.steering, meta: bits.join(" · ") });
    setStatus("");
  } catch {
    messages.pop();
    paint({ role: "assistant", content: "انقطع الاتصال بالخادم." });
    setStatus("");
  } finally {
    busy = false;
    send.disabled = false;
    promptBox.focus();
  }
}

send.addEventListener("click", sendTurn);
promptBox.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    sendTurn();
  }
});
reset.addEventListener("click", () => {
  messages = [];
  thread.replaceChildren();
  setStatus("");
  promptBox.focus();
});

loadProfiles();
