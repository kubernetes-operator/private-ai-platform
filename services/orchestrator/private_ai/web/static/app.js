// Private AI 웹 화면. 외부 라이브러리 없음(오프라인/CDN 금지).
// 보안: 모든 텍스트는 textContent로만 표시(innerHTML 미사용 → 모델 출력의 HTML/스크립트 실행 불가).
//       access/refresh token은 메모리에만 보관(새로고침 시 Keycloak SSO로 재로그인).
"use strict";

const $ = (id) => document.getElementById(id);
const state = { cfg: null, token: null, refresh: null, idToken: null, exp: 0, sid: null, abort: null, busy: false };

// ------------------------------------------------------------ OIDC (Authorization Code + PKCE S256)
const b64url = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const rand = (n) => b64url(crypto.getRandomValues(new Uint8Array(n)));
const oidc = (p) => state.cfg.issuer + "/protocol/openid-connect/" + p;
const redirectUri = () => location.origin + "/";

async function login() {
  const verifier = rand(48), st = rand(16), nonce = rand(16);
  const challenge = b64url(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier)));
  sessionStorage.setItem("pkce", JSON.stringify({ verifier, st, nonce }));  // 리다이렉트 왕복 동안만, token 아님
  const q = new URLSearchParams({ client_id: state.cfg.client_id, response_type: "code", redirect_uri: redirectUri(),
    scope: "openid", state: st, nonce, code_challenge: challenge, code_challenge_method: "S256" });
  location.assign(oidc("auth") + "?" + q);
}

function claims(jwt) {
  try { return JSON.parse(atob(jwt.split(".")[1].replace(/-/g, "+").replace(/_/g, "/"))); } catch { return {}; }
}

function keep(tok) {
  state.token = tok.access_token;
  state.refresh = tok.refresh_token || state.refresh;
  state.idToken = tok.id_token || state.idToken;
  state.exp = Date.now() + (tok.expires_in || 300) * 1000 - 15000;
}

async function tokenRequest(body) {
  const r = await fetch(oidc("token"), { method: "POST", body: new URLSearchParams({ client_id: state.cfg.client_id, ...body }) });
  if (!r.ok) throw new Error("token " + r.status);
  return r.json();
}

async function handleCallback() {
  const q = new URLSearchParams(location.search);
  if (!q.has("code") && !q.has("error")) return false;
  history.replaceState(null, "", "/");
  const saved = JSON.parse(sessionStorage.getItem("pkce") || "{}");
  sessionStorage.removeItem("pkce");
  if (q.has("error") || q.get("state") !== saved.st) throw new Error("로그인이 취소되었거나 유효하지 않습니다.");
  const tok = await tokenRequest({ grant_type: "authorization_code", code: q.get("code"), redirect_uri: redirectUri(),
                                   code_verifier: saved.verifier });
  if (claims(tok.id_token || "").nonce !== saved.nonce) throw new Error("로그인 검증 실패(nonce)");
  keep(tok);
  return true;
}

async function accessToken() {
  if (state.token && Date.now() < state.exp) return state.token;
  if (!state.refresh) throw new AuthError();
  try { keep(await tokenRequest({ grant_type: "refresh_token", refresh_token: state.refresh })); }
  catch { state.token = state.refresh = null; throw new AuthError(); }
  return state.token;
}

class AuthError extends Error { constructor() { super("다시 로그인하세요."); } }

function logout() {
  const q = new URLSearchParams({ client_id: state.cfg.client_id, post_logout_redirect_uri: redirectUri() });
  if (state.idToken) q.set("id_token_hint", state.idToken);
  state.token = state.refresh = null;
  location.assign(oidc("logout") + "?" + q);
}

// ------------------------------------------------------------ API
async function api(method, path, body) {
  const r = await fetch(path, { method, headers: { Authorization: "Bearer " + await accessToken(),
    ...(body ? { "Content-Type": "application/json" } : {}) }, body: body ? JSON.stringify(body) : undefined });
  if (r.status === 401) { showLogin("세션이 만료되었습니다. 다시 로그인하세요."); throw new AuthError(); }
  const data = r.status === 204 ? null : await r.json().catch(() => null);
  if (!r.ok) throw new Error(errorText(r.status, data));
  return data;
}

function errorText(status, data) {
  const known = { 403: "권한이 없습니다(관리자에게 ai-users 그룹 요청).", 409: "이전 요청이 아직 처리 중입니다.",
    429: "요청이 너무 많습니다. 잠시 후 다시 시도하세요.", 503: "GPU가 바쁩니다. 잠시 후 다시 시도하세요.",
    504: "응답 시간이 초과되었습니다.", 502: "모델이 응답하지 않습니다." };
  return known[status] || `오류 ${status}${data && data.detail ? ": " + data.detail : ""}`;
}

// SSE(POST) 수신: queued/start/token/done/error
async function streamChat(query, onToken, onEvent) {
  state.abort = new AbortController();
  const r = await fetch("/api/v1/stream", { method: "POST", signal: state.abort.signal,
    headers: { Authorization: "Bearer " + await accessToken(), "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify({ query, session_id: state.sid, ...(state.search ? { search: true } : {}) }) });
  if (r.status === 401) { showLogin("세션이 만료되었습니다. 다시 로그인하세요."); throw new AuthError(); }
  if (!r.ok) throw new Error(errorText(r.status, await r.json().catch(() => null)));
  const reader = r.body.getReader(), dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const block = buf.slice(0, i); buf = buf.slice(i + 2);
      let ev = "message", data = "";
      for (const line of block.split("\n")) {
        if (line.startsWith("event: ")) ev = line.slice(7);
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      const d = data ? JSON.parse(data) : {};
      if (ev === "token") onToken(d.text);
      else if (ev === "error") throw new Error(errorText(d.status, d));
      else onEvent(ev, d);
    }
  }
}

// ------------------------------------------------------------ 안전한 Markdown 렌더링(DOM, textContent만 사용)
function renderMarkdown(el, text) {
  el.replaceChildren();
  const lines = text.split("\n");
  let list = null, para = null;
  const flush = () => { list = null; para = null; };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (line.startsWith("```")) {
      const pre = document.createElement("pre"), code = document.createElement("code"), body = [];
      for (i++; i < lines.length && !lines[i].startsWith("```"); i++) body.push(lines[i]);
      code.textContent = body.join("\n"); pre.append(code); el.append(pre); flush(); continue;
    }
    const h = line.match(/^(#{1,3})\s+(.*)/);
    const li = line.match(/^\s*(?:[-*]|\d+\.)\s+(.*)/);
    if (h) { const e = document.createElement("h" + h[1].length); inline(e, h[2]); el.append(e); flush(); }
    else if (li) {
      if (!list) { list = document.createElement(/^\s*\d/.test(line) ? "ol" : "ul"); el.append(list); para = null; }
      const e = document.createElement("li"); inline(e, li[1]); list.append(e);
    } else if (!line.trim()) flush();
    else {
      if (!para) { para = document.createElement("p"); el.append(para); list = null; }
      else para.append(document.createElement("br"));
      inline(para, line);
    }
  }
}

function inline(parent, text) {  // `code`, **bold** 만 지원
  for (const part of text.split(/(`[^`]+`|\*\*[^*]+\*\*)/)) {
    if (!part) continue;
    let e;
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) { e = document.createElement("code"); e.textContent = part.slice(1, -1); }
    else if (part.startsWith("**") && part.endsWith("**") && part.length > 4) { e = document.createElement("strong"); e.textContent = part.slice(2, -2); }
    else e = document.createTextNode(part);
    parent.append(e);
  }
}

function safeUrl(u) {  // 출처 링크: http/https만 허용(javascript: 등 차단)
  try { const x = new URL(u); return ["http:", "https:"].includes(x.protocol) ? x.href : null; } catch { return null; }
}

function renderSources(el, sources) {
  const box = document.createElement("div"); box.className = "sources";
  const head = document.createElement("div"); head.textContent = "출처 (외부 웹, 검증 필요)"; box.append(head);
  sources.forEach((s, i) => {
    const href = safeUrl(s.url); if (!href) return;
    const a = document.createElement("a");
    a.href = href; a.target = "_blank"; a.rel = "noopener noreferrer nofollow";
    a.textContent = `[${i + 1}] ${s.title}`; a.title = href;
    box.append(a);
  });
  el.append(box);
}

function searchSummary(d) {
  const kinds = { ip: "IP", account: "계정", name: "이름", phone: "전화번호", deny: "금지어" };
  const red = Object.entries(d.redacted || {}).map(([k, n]) => `${kinds[k] || k} ${n}`).join(", ");
  const base = d.status === "unavailable" ? "웹 검색 실패(검색 없이 답변)" :
               d.status === "skipped" ? "민감 정보만 있어 검색 생략" : `웹 검색 결과 ${d.results}건`;
  return base + (red ? ` · 검색어에서 제외: ${red}` : "");
}

// ------------------------------------------------------------ 화면
function addMessage(role, text) {
  $("empty").hidden = true;
  const el = document.createElement("div");
  el.className = "msg " + role;
  if (role === "ai") renderMarkdown(el, text); else el.textContent = text;
  $("messages").append(el);
  el.scrollIntoView({ block: "end" });
  return el;
}

function setBusy(b) {
  state.busy = b;
  $("send").hidden = b; $("stop").hidden = !b; $("input").disabled = b;
  if (!b) { $("status").textContent = ""; $("input").focus(); }
}

async function loadSessions() {
  const { sessions } = await api("GET", "/api/v1/sessions");
  const nav = $("sessions");
  nav.replaceChildren();
  for (const s of sessions) {
    const row = document.createElement("div"); row.className = "sess" + (s.id === state.sid ? " active" : "");
    const open = document.createElement("button"); open.className = "open"; open.textContent = s.title || "(제목 없음)";
    open.onclick = () => openSession(s.id);
    const del = document.createElement("button"); del.className = "del"; del.textContent = "✕"; del.title = "삭제";
    del.onclick = async () => {
      if (!confirm("이 대화를 삭제할까요?")) return;
      await api("DELETE", "/api/v1/sessions/" + s.id);
      if (s.id === state.sid) newChat();
      loadSessions();
    };
    row.append(open, del); nav.append(row);
  }
}

function newChat() {
  state.sid = null;
  $("messages").replaceChildren($("empty")); $("empty").hidden = false;
  $("title").textContent = "새 대화";
  document.querySelectorAll(".sess").forEach((e) => e.classList.remove("active"));
}

async function openSession(id) {
  if (state.busy) return;
  const d = await api("GET", "/api/v1/sessions/" + id);
  state.sid = d.id;
  $("messages").replaceChildren($("empty"));
  for (const m of d.messages) addMessage(m.role === "user" ? "user" : "ai", m.content);
  if (!d.messages.length) $("empty").hidden = false;
  $("title").textContent = d.title || "(제목 없음)";
  $("sidebar").classList.remove("open");
  loadSessions();
}

async function send(text) {
  if (!text.trim() || state.busy) return;
  setBusy(true);
  addMessage("user", text);
  const el = addMessage("ai", "");
  let answer = "", sources = [], note = null;
  try {
    if (!state.sid) {
      state.sid = (await api("POST", "/api/v1/sessions", { title: text.slice(0, 40) })).id;
      $("title").textContent = text.slice(0, 40);
    }
    await streamChat(text, (t) => { answer += t; renderMarkdown(el, answer); if (note) el.prepend(note); el.scrollIntoView({ block: "end" }); },
      (ev, d) => {
        if (ev === "search") {
          sources = d.sources || [];
          note = document.createElement("div"); note.className = "meta"; note.textContent = searchSummary(d);
          el.prepend(note);
        }
        if (ev === "done" && sources.length) renderSources(el, sources);
        if (ev === "done" && d.done_reason === "length") {
          const cut = document.createElement("div"); cut.className = "meta";
          cut.textContent = "답변이 길이 제한에 도달해 중간에 끝났습니다. \"계속\"이라고 입력하면 이어서 답합니다.";
          el.append(cut);
        }
        if (ev === "queued") $("status").textContent = d.position ? `대기 순번 ${d.position}` : "대기 중";
        if (ev === "start") $("status").textContent = "생성 중…";
      });
    loadSessions();
  } catch (e) {
    if (e.name === "AbortError") { const m = document.createElement("div"); m.className = "meta"; m.textContent = "[중지됨]"; el.append(m); }
    else if (!(e instanceof AuthError)) { el.classList.add("error"); el.textContent = e.message; }
  } finally { state.abort = null; setBusy(false); }
}

function showLogin(message) {
  $("app").hidden = true; $("login").hidden = false;
  $("login-error").hidden = !message; $("login-error").textContent = message || "";
}

async function showApp() {
  const me = await api("GET", "/api/v1/me");
  const plugins = await api("GET", "/api/v1/plugins").catch(() => ({}));
  $("search-toggle").hidden = !plugins.external_search;
  $("who").textContent = (claims(state.idToken || "").preferred_username || "") + " · " + me.roles.join(", ");
  $("login").hidden = true; $("app").hidden = false;
  await loadSessions();
  $("input").focus();
}

function bind() {
  $("login-btn").onclick = login;
  $("logout").onclick = logout;
  $("new-chat").onclick = () => { if (!state.busy) newChat(); };
  $("toggle-side").onclick = () => $("sidebar").classList.toggle("open");
  $("stop").onclick = () => state.abort && state.abort.abort();
  $("search").onchange = (e) => { state.search = e.target.checked; };
  $("delete-data").onclick = async () => {
    if (!confirm("내 대화가 모두 삭제되며 되돌릴 수 없습니다. 계속할까요?")) return;
    const r = await api("DELETE", "/api/v1/me/data");
    newChat(); loadSessions(); alert(`삭제됨: 대화 ${r.deleted_sessions}개`);
  };
  const input = $("input");
  input.addEventListener("input", () => { input.style.height = "auto"; input.style.height = input.scrollHeight + "px"; });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("composer").requestSubmit(); }
  });
  $("composer").onsubmit = (e) => { e.preventDefault(); const t = input.value; input.value = ""; input.style.height = "auto"; send(t); };
  // PWA 설치
  let deferred = null;
  window.addEventListener("beforeinstallprompt", (e) => { e.preventDefault(); deferred = e; $("install").hidden = false; });
  $("install").onclick = async () => { if (deferred) { deferred.prompt(); deferred = null; $("install").hidden = true; } };
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
}

async function main() {
  bind();
  state.cfg = await (await fetch("/web-config.json")).json();
  try {
    if (await handleCallback()) return await showApp();
  } catch (e) { return showLogin(e.message); }
  showLogin();
}

main();
