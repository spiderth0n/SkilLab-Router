// SkilLab-Router PWA: chat with the router's HTTP API. Works on phones (360px+) and desktops, offline shell via sw.js.
(function () {
  const $ = (id) => document.getElementById(id);
  const log = $("log"), q = $("q");
  let session = localStorage.getItem("skr.session") || null;
  let base = localStorage.getItem("skr.api") || (location.pathname.startsWith("/app/") ? "" : "http://127.0.0.1:8788");
  let token = localStorage.getItem("skr.token") || "";
  let lastOptions = [];  // numbered suggestions (or choices) from the previous reply
  const NUMBER = /^\s*(?:#|option\s*)?(\d{1,3})\s*[.):]?\s*$/i;
  $("voice").checked = localStorage.getItem("skr.voice") === "1";

  function headers() { const h = { "Content-Type": "application/json" }; if (token) h.Authorization = "Bearer " + token; return h; }
  function esc(s) { return String(s).replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c])); }
  function add(html, cls) { const d = document.createElement("div"); d.className = "msg " + (cls || ""); d.innerHTML = html; log.appendChild(d); log.scrollTop = log.scrollHeight; return d; }
  function speak(text) { if (!$("voice").checked || !("speechSynthesis" in window)) return; speechSynthesis.cancel(); speechSynthesis.speak(new SpeechSynthesisUtterance(text)); }

  async function call(path, body) {
    const r = await fetch(base + path, { method: body ? "POST" : "GET", headers: headers(), body: body ? JSON.stringify(body) : undefined });
    if (!r.ok) throw new Error(r.status + " " + (await r.text()).slice(0, 200));
    return r.json();
  }

  function render(res) {
    session = res.session_id; localStorage.setItem("skr.session", session);
    const skill = res.skill ? '<div class="meta">' + esc(res.skill.name) + " · " + esc(res.skill.tier) + "/" + esc(res.skill.category) + " · " + esc(res.status) + "</div>" : '<div class="meta">' + esc(res.status) + "</div>";
    const heals = ((res.sentinel && res.sentinel.heals) || []).map((h) => '<div class="heal">Sentinel: ' + esc(h.cls) + " → " + esc(h.healer.name) + "</div>").join("");
    const d = add(skill + heals + "<div>" + esc(res.speech) + "</div><details><summary>Details</summary><pre>" + esc(res.display) + "</pre></details>");
    const chips = document.createElement("div"); chips.className = "chips";
    (res.next_options || []).forEach((o) => { const b = document.createElement("button"); b.className = "chip"; b.textContent = o; b.onclick = () => send(o); chips.appendChild(b); });
    d.appendChild(chips);
    lastOptions = res.next_options || [];
    speak(res.speech);
  }

  async function send(text) {
    if (!text.trim()) return;
    add(esc(text), "me");
    try {
      let pending = null;
      if (session) { try { pending = (await call("/v1/sessions/" + session)).pending; } catch (e) { pending = null; } }
      // A bare number picks the matching suggestion from the previous reply instead of starting a new request.
      // Out-of-range numbers are sent as-is; the server answers with a friendly prompt and routes nothing.
      const m = NUMBER.exec(text);
      const n = m ? parseInt(m[1], 10) : 0;
      const picked = m && n >= 1 && n <= lastOptions.length ? lastOptions[n - 1] : text;
      const res = pending ? await call("/v1/sessions/" + session + "/resume", { answer: picked }) : await call("/v1/route", { request: picked, session_id: session });
      render(res);
    } catch (e) {
      add("Could not reach the router at <b>" + esc(base || location.origin) + "</b>: " + esc(e.message) + '<div class="meta">Start it with <code>skillab-router serve</code>, or set the API address in ⚙.</div>');
    }
  }

  $("f").onsubmit = (e) => { e.preventDefault(); const t = q.value; q.value = ""; send(t); };
  $("voice").onchange = () => localStorage.setItem("skr.voice", $("voice").checked ? "1" : "0");
  $("settings").onclick = () => {
    const b = prompt("Router API address (empty = this site)", base); if (b !== null) { base = b.replace(/\/$/, ""); localStorage.setItem("skr.api", base); }
    const t = prompt("Bearer token (optional)", token); if (t !== null) { token = t; localStorage.setItem("skr.token", token); }
    if (confirm("Start a new conversation?")) { session = null; lastOptions = []; localStorage.removeItem("skr.session"); }
    stats();
  };
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (SR) {
    $("mic").onclick = () => { const r = new SR(); r.lang = navigator.language || "en-US"; r.onresult = (e) => send(e.results[0][0].transcript); r.start(); };
  } else { $("mic").style.display = "none"; }
  async function stats() { try { const i = await call("/v1/info"); $("stats").textContent = i.catalog.total + " skills · " + i.provider.name; } catch (e) { $("stats").textContent = "offline"; } }
  stats();
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("./sw.js").catch(() => {});
})();
