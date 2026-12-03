"""Self-contained HTML/CSS/JS local activity dashboard for Gemini Local Workspace MCP."""

from __future__ import annotations

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Gemini Local MCP — Activity Monitor</title>
<style>
  :root {
    --bg: #0f172a;
    --panel: #1e293b;
    --panel-2: #162033;
    --border: #334155;
    --text: #e2e8f0;
    --muted: #94a3b8;
    --read: #38bdf8;
    --write: #f59e0b;
    --exec: #f43f5e;
    --ws: #34d399;
    --err: #ef4444;
    --ok: #22c55e;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", sans-serif;
    background: var(--bg);
    color: var(--text);
    font-size: 14px;
  }
  header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding: 14px 20px;
    background: var(--panel);
    border-bottom: 1px solid var(--border);
  }
  .title-block h1 { margin: 0; font-size: 18px; font-weight: 700; }
  .title-block .sub { color: var(--muted); font-size: 12px; margin-top: 3px; font-family: monospace; }
  .header-actions { display: flex; align-items: center; gap: 8px; }
  .live-pill {
    display: inline-flex; align-items: center; gap: 6px;
    padding: 5px 10px; border-radius: 999px;
    background: rgba(34, 197, 94, 0.14); color: #86efac; font-size: 12px; font-weight: 600;
  }
  .live-pill.off { background: rgba(239, 68, 68, 0.18); color: #fca5a5; }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: currentColor; }
  button {
    background: #334155; color: var(--text); border: 1px solid #475569;
    padding: 6px 12px; border-radius: 6px; cursor: pointer; font-size: 12px; font-weight: 600;
  }
  button:hover { background: #475569; }
  main { padding: 16px 20px; max-width: 1500px; margin: 0 auto; }
  .kpis {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
    gap: 10px; margin-bottom: 14px;
  }
  .kpi {
    background: var(--panel); border: 1px solid var(--border); border-radius: 8px;
    padding: 12px 14px;
  }
  .kpi .label { color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: .05em; }
  .kpi .val { font-size: 24px; font-weight: 700; margin-top: 4px; }
  .kpi.read .val { color: var(--read); }
  .kpi.write .val { color: var(--write); }
  .kpi.exec .val { color: var(--exec); }
  .kpi.err .val { color: var(--err); }
  .toolbar {
    display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 12px;
  }
  .filter-btn { background: var(--panel); border: 1px solid var(--border); }
  .filter-btn.active { background: #2563eb; border-color: #3b82f6; color: #fff; }
  input[type="search"] {
    flex: 1; min-width: 220px; background: var(--panel); color: var(--text);
    border: 1px solid var(--border); border-radius: 6px; padding: 7px 10px; font-size: 13px;
  }
  .layout {
    display: grid; grid-template-columns: 1.55fr 1fr; gap: 14px; align-items: start;
  }
  @media (max-width: 1020px) { .layout { grid-template-columns: 1fr; } }
  .card {
    background: var(--panel); border: 1px solid var(--border); border-radius: 8px; overflow: hidden;
  }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  thead { background: var(--panel-2); color: var(--muted); text-align: left; font-size: 11px; text-transform: uppercase; }
  th, td { padding: 9px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }
  tbody tr { cursor: pointer; }
  tbody tr:hover { background: rgba(148, 163, 184, 0.08); }
  tbody tr.selected { background: rgba(56, 189, 248, 0.14); }
  .badge {
    display: inline-block; padding: 2px 7px; border-radius: 4px; font-size: 11px; font-weight: 700;
  }
  .b-READ { background: rgba(56,189,248,.18); color: #7dd3fc; }
  .b-WRITE { background: rgba(245,158,11,.2); color: #fcd34d; }
  .b-EXEC { background: rgba(244,63,94,.2); color: #fda4af; }
  .b-WORKSPACE { background: rgba(52,211,153,.18); color: #6ee7b7; }
  .b-OTHER { background: rgba(148,163,184,.2); color: #cbd5e1; }
  .st-ok { color: var(--ok); font-weight: 600; }
  .st-error { color: var(--err); font-weight: 600; }
  .st-running { color: #facc15; font-weight: 600; }
  .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; word-break: break-all; }
  .detail { padding: 14px; }
  .detail h2 { margin: 0 0 10px 0; font-size: 15px; }
  .detail-meta { color: var(--muted); font-size: 12px; margin-bottom: 12px; line-height: 1.6; }
  .section-title { font-size: 11px; text-transform: uppercase; color: var(--muted); margin: 12px 0 6px; font-weight: 700; }
  pre {
    margin: 0; background: #0b1220; border: 1px solid var(--border); border-radius: 6px;
    padding: 10px; overflow-x: auto; font-size: 12px; line-height: 1.45; max-height: 320px;
    white-space: pre-wrap; word-break: break-word;
  }
  .diff-add { color: #86efac; display: block; }
  .diff-del { color: #fca5a5; display: block; }
  .diff-hdr { color: #7dd3fc; display: block; }
  .empty { padding: 28px; text-align: center; color: var(--muted); }
</style>
</head>
<body>
<header>
  <div class="title-block">
    <h1>Gemini Local MCP — Activity Monitor</h1>
    <div class="sub" id="ws-info">Workspace: (chưa chọn) | Allowed roots: (không giới hạn)</div>
  </div>
  <div class="header-actions">
    <span class="live-pill" id="live-pill"><span class="dot"></span><span id="live-text">Live</span></span>
    <button id="btn-pause" type="button">Tạm dừng</button>
    <button id="btn-clear" type="button">Xóa log</button>
  </div>
</header>

<main>
  <section class="kpis">
    <div class="kpi"><div class="label">Tổng Request</div><div class="val" id="c-total">0</div></div>
    <div class="kpi read"><div class="label">READ (Đọc)</div><div class="val" id="c-read">0</div></div>
    <div class="kpi write"><div class="label">WRITE (Sửa/Ghi)</div><div class="val" id="c-write">0</div></div>
    <div class="kpi exec"><div class="label">EXEC (Chạy lệnh)</div><div class="val" id="c-exec">0</div></div>
    <div class="kpi err"><div class="label">ERROR</div><div class="val" id="c-err">0</div></div>
  </section>

  <section class="toolbar">
    <button class="filter-btn active" data-filter="ALL">Tất cả</button>
    <button class="filter-btn" data-filter="READ">READ</button>
    <button class="filter-btn" data-filter="WRITE">WRITE</button>
    <button class="filter-btn" data-filter="EXEC">EXEC</button>
    <button class="filter-btn" data-filter="WORKSPACE">WORKSPACE</button>
    <button class="filter-btn" data-filter="ERROR">ERROR</button>
    <input id="search" type="search" placeholder="Lọc theo tên file, lệnh terminal, thư mục hoặc tool..." />
  </section>

  <section class="layout">
    <div class="card">
      <table>
        <thead>
          <tr>
            <th style="width:74px">Giờ</th>
            <th style="width:88px">Nhóm</th>
            <th style="width:150px">Tool</th>
            <th>Đích tác động (File / Lệnh)</th>
            <th style="width:76px">T/gian</th>
            <th style="width:72px">Trạng thái</th>
          </tr>
        </thead>
        <tbody id="tbody"></tbody>
      </table>
      <div class="empty" id="empty-msg">Chưa có request nào. Khi Gemini đọc file, sửa code hoặc chạy lệnh, log sẽ hiện trực tiếp tại đây.</div>
    </div>

    <div class="card detail" id="detail-panel">
      <h2>Chi tiết request</h2>
      <div class="empty">Chọn một dòng bên trái để xem tham số, thư mục workspace, diff thay đổi hoặc output lệnh.</div>
    </div>
  </section>
</main>

<script>
const state = {
  events: [],
  filter: "ALL",
  query: "",
  paused: false,
  selectedId: null,
  meta: {}
};

function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

function updateMeta(meta) {
  if (!meta) return;
  state.meta = meta;
  const ws = meta.active_workspace || "(chưa chọn)";
  const roots = (meta.allowed_roots && meta.allowed_roots.length)
    ? meta.allowed_roots.join(", ")
    : "(không giới hạn)";
  document.getElementById("ws-info").textContent = `Workspace: ${ws}  |  Allowed roots: ${roots}`;
}

function upsertEvent(ev) {
  const idx = state.events.findIndex(x => x.id === ev.id);
  if (idx >= 0) state.events[idx] = ev;
  else state.events.unshift(ev);
  if (state.events.length > 500) state.events.length = 500;
}

function renderCounts() {
  let read = 0, write = 0, exec = 0, err = 0;
  for (const e of state.events) {
    if (e.category === "READ") read++;
    else if (e.category === "WRITE") write++;
    else if (e.category === "EXEC") exec++;
    if (e.status === "error") err++;
  }
  document.getElementById("c-total").textContent = state.events.length;
  document.getElementById("c-read").textContent = read;
  document.getElementById("c-write").textContent = write;
  document.getElementById("c-exec").textContent = exec;
  document.getElementById("c-err").textContent = err;
}

function renderDiffHtml(diffText) {
  return diffText.split("\n").map(line => {
    if (line.startsWith("+++") || line.startsWith("---") || line.startsWith("@@")) {
      return `<span class="diff-hdr">${esc(line)}</span>`;
    }
    if (line.startsWith("+")) return `<span class="diff-add">${esc(line)}</span>`;
    if (line.startsWith("-")) return `<span class="diff-del">${esc(line)}</span>`;
    return esc(line) + "\n";
  }).join("");
}

function renderDetail() {
  const panel = document.getElementById("detail-panel");
  const ev = state.events.find(x => x.id === state.selectedId);
  if (!ev) {
    panel.innerHTML = '<h2>Chi tiết request</h2><div class="empty">Chọn một dòng bên trái để xem tham số, thư mục workspace, diff thay đổi hoặc output lệnh.</div>';
    return;
  }
  let html = `
    <h2>#${ev.id} — <span class="badge b-${esc(ev.category)}">${esc(ev.category)}</span> <span class="mono">${esc(ev.tool)}</span></h2>
    <div class="detail-meta">
      <div><strong>Thời gian:</strong> ${esc(ev.iso_time)} (${ev.duration_ms != null ? ev.duration_ms + " ms" : "đang chạy..."})</div>
      <div><strong>Workspace:</strong> <span class="mono">${esc(ev.workspace)}</span></div>
      <div><strong>Đích tác động:</strong> <span class="mono">${esc(ev.target)}</span></div>
      <div><strong>Trạng thái:</strong> <span class="st-${esc(ev.status)}">${esc(ev.status)}</span></div>
    </div>
    <div class="section-title">Tham số đầu vào (Arguments)</div>
    <pre class="mono">${esc(JSON.stringify(ev.arguments || {}, null, 2))}</pre>
  `;
  if (ev.error) {
    html += `<div class="section-title">Lỗi (Error)</div><pre class="mono" style="color:#fca5a5">${esc(ev.error)}</pre>`;
  }
  if (ev.diff) {
    html += `<div class="section-title">Thay đổi (Unified Diff)</div><pre class="mono">${renderDiffHtml(ev.diff)}</pre>`;
  }
  if (ev.output_preview) {
    html += `<div class="section-title">Kết quả / Output</div><pre class="mono">${esc(ev.output_preview)}</pre>`;
  }
  panel.innerHTML = html;
}

function renderTable() {
  renderCounts();
  const q = state.query.toLowerCase();
  const filtered = state.events.filter(ev => {
    if (state.filter === "ERROR" && ev.status !== "error") return false;
    else if (state.filter !== "ALL" && state.filter !== "ERROR" && ev.category !== state.filter) return false;
    if (!q) return true;
    const hay = `${ev.tool} ${ev.target} ${ev.workspace} ${ev.error || ""}`.toLowerCase();
    return hay.includes(q);
  });

  const tbody = document.getElementById("tbody");
  const empty = document.getElementById("empty-msg");
  empty.style.display = filtered.length ? "none" : "block";

  tbody.innerHTML = filtered.map(ev => `
    <tr class="${ev.id === state.selectedId ? "selected" : ""}" data-id="${ev.id}">
      <td class="mono">${esc(ev.timestamp)}</td>
      <td><span class="badge b-${esc(ev.category)}">${esc(ev.category)}</span></td>
      <td class="mono">${esc(ev.tool)}</td>
      <td class="mono">${esc(ev.target)}<div style="color:#64748b;font-size:11px;margin-top:2px">${esc(ev.workspace)}</div></td>
      <td class="mono">${ev.duration_ms != null ? ev.duration_ms + "ms" : "..."}</td>
      <td class="st-${esc(ev.status)}">${esc(ev.status)}</td>
    </tr>
  `).join("");

  for (const tr of tbody.querySelectorAll("tr")) {
    tr.addEventListener("click", () => {
      state.selectedId = Number(tr.dataset.id);
      renderTable();
      renderDetail();
    });
  }
  renderDetail();
}

async function loadInitial() {
  const res = await fetch("/api/events");
  const data = await res.json();
  updateMeta(data.meta);
  state.events = data.events || [];
  renderTable();
}

function connectSSE() {
  const pill = document.getElementById("live-pill");
  const text = document.getElementById("live-text");
  const es = new EventSource("/api/events/stream");
  es.onopen = () => { pill.classList.remove("off"); text.textContent = "Live"; };
  es.onerror = () => { pill.classList.add("off"); text.textContent = "Mất kết nối..."; };
  es.onmessage = (e) => {
    if (state.paused) return;
    try {
      const msg = JSON.parse(e.data);
      if (msg.meta) updateMeta(msg.meta);
      if (msg.type === "clear") {
        state.events = [];
        state.selectedId = null;
        renderTable();
      } else if (msg.type === "event" && msg.event) {
        upsertEvent(msg.event);
        renderTable();
      }
    } catch (_) {}
  };
}

for (const btn of document.querySelectorAll(".filter-btn")) {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".filter-btn").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    state.filter = btn.dataset.filter;
    renderTable();
  });
}
document.getElementById("search").addEventListener("input", (e) => {
  state.query = e.target.value;
  renderTable();
});
document.getElementById("btn-pause").addEventListener("click", (e) => {
  state.paused = !state.paused;
  e.target.textContent = state.paused ? "Tiếp tục" : "Tạm dừng";
});
document.getElementById("btn-clear").addEventListener("click", async () => {
  await fetch("/api/events/clear", { method: "POST" });
  state.events = [];
  state.selectedId = null;
  renderTable();
});

loadInitial().then(connectSSE);
</script>
</body>
</html>
"""
