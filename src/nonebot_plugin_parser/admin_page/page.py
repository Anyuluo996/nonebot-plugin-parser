"""管理页前端：单文件 HTML（无外部 CDN 依赖，内网/离线环境可直接打开）。

只做一个静态壳 + 原生 JS：token 保存在 localStorage（不支持 ``?token=`` URL
预填——query string 会落 uvicorn 访问日志），所有数据经 ``Authorization:
Bearer`` 头取自本页 ``/api/*`` 端点。作为 Python 字符串内嵌而非独立静态文件
——打包面保持纯 .py，部署零额外产物。PAGE_HTML 用原始字符串保留字面反斜杠，
前端 JS 正则无需双写。
"""

PAGE_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Parser 管理页</title>
<style>
:root { --bg:#12141a; --card:#1c1f27; --line:#2b2f3a; --fg:#e2e6ee; --dim:#8b93a5;
        --ok:#4caf7d; --bad:#e06060; --warn:#d9a441; --acc:#5b9bd5; }
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--fg);
       font:14px/1.5 "Segoe UI","Microsoft YaHei",sans-serif; }
.wrap { max-width:1080px; margin:0 auto; padding:16px; }
h1 { font-size:18px; margin:0 0 4px; }
.sub { color:var(--dim); font-size:12px; margin-bottom:12px; }
.card { background:var(--card); border:1px solid var(--line); border-radius:8px;
        padding:14px 16px; margin-bottom:14px; }
.card h2 { font-size:15px; margin:0 0 10px; display:flex; align-items:center; gap:8px; }
.badge { font-size:11px; color:var(--dim); font-weight:normal; }
button { background:#2a2f3d; color:var(--fg); border:1px solid var(--line);
         border-radius:6px; padding:5px 12px; cursor:pointer; font-size:13px; }
button:hover { border-color:var(--acc); }
button.primary { background:var(--acc); border-color:var(--acc); color:#fff; }
button.danger { border-color:var(--bad); color:var(--bad); }
button:disabled { opacity:.5; cursor:default; }
input[type=text], input[type=password], input[type=number] {
  background:#12141a; border:1px solid var(--line); color:var(--fg);
  border-radius:6px; padding:5px 8px; font-size:13px; }
.chip { display:inline-flex; align-items:center; gap:6px; border:1px solid var(--line);
        border-radius:14px; padding:3px 10px; margin:3px; cursor:pointer;
        user-select:none; font-size:12.5px; }
.chip .dot { width:8px; height:8px; border-radius:50%; background:var(--ok); }
.chip.off .dot { background:var(--bad); }
.chip:hover { border-color:var(--acc); }
.chip.global-off { opacity:.65; border-style:dashed; }
table { width:100%; border-collapse:collapse; font-size:13px; }
th, td { text-align:left; padding:6px 8px; border-bottom:1px solid var(--line); vertical-align:top; }
th { color:var(--dim); font-weight:normal; }
tr:hover td { background:#20242e; }
.tag { display:inline-block; border-radius:4px; padding:1px 6px; font-size:11.5px;
       margin:1px 2px; background:#2a2f3d; border:1px solid var(--line); }
.tag.off { background:#3a2530; border-color:#6b3a4a; color:#e58ea0; }
.tag.on-all { background:#233a2e; border-color:#3a6b4f; color:#7ed6a2; }
.muted { color:var(--dim); }
.ok-text { color:var(--ok); }
.bad-text { color:var(--bad); }
.row-actions { white-space:nowrap; }
#toast { position:fixed; right:16px; bottom:16px; display:flex; flex-direction:column; gap:8px; z-index:9; }
.toast { background:var(--card); border:1px solid var(--line); border-left:3px solid var(--acc);
         border-radius:6px; padding:8px 14px; min-width:200px; box-shadow:0 4px 12px rgba(0,0,0,.4); }
.toast.err { border-left-color:var(--bad); }
.toast.ok { border-left-color:var(--ok); }
dialog { background:var(--card); color:var(--fg); border:1px solid var(--line);
         border-radius:10px; max-width:720px; width:92vw; padding:18px; }
dialog::backdrop { background:rgba(0,0,0,.6); }
.plat-grid { display:flex; flex-wrap:wrap; margin:8px 0; }
label.boolrow { display:flex; align-items:center; gap:8px; padding:4px 0; cursor:pointer; }
.small { font-size:12px; }
.cfg-note { color:var(--dim); font-size:12px; margin-top:6px; }
.botline { margin:2px 0; }
.section-tip { color:var(--dim); font-size:12px; margin-bottom:8px; }
details.grp summary { cursor:pointer; }
code { background:#12141a; border-radius:4px; padding:1px 5px; font-size:12px; }
</style>
</head>
<body>
<div class="wrap">
  <h1>Parser 管理页</h1>
  <div class="sub" id="metaLine">未连接</div>

  <div class="card" id="authCard">
    <b>访问令牌</b>
    <span class="muted small">(parser_admin_page_token，保存在本浏览器 localStorage)</span>
    <div style="margin-top:8px; display:flex; gap:8px;">
      <input type="password" id="token" style="flex:1" placeholder="粘贴管理页令牌">
      <button class="primary" id="btnConnect">连接</button>
    </div>
  </div>

  <div id="content" style="display:none">

    <div class="card">
      <h2>全局平台开关 <span class="badge">作用于所有群聊；私聊不受限。点击切换。</span></h2>
      <div id="globalPlats" class="plat-grid"></div>
      <div style="margin-top:8px; display:flex; gap:8px;">
        <button id="btnGlobalAllOn">清空全局定制（全部恢复开启）</button>
        <button class="danger" id="btnGlobalAllOff">全局关闭全部平台</button>
      </div>
    </div>

    <div class="card">
      <h2>运行时配置 <span class="badge">即时生效，重启不丢（存 runtime_overrides.json）；
        「恢复默认」回落 .env 值。</span></h2>
      <table id="cfgTable"></table>
      <div class="cfg-note">仅列出运行时可热改的白名单字段；并发上限/emoji 样式/代理/render 后端
        等启动期冻结字段与凭据类不在此列，需改 .env 并重启。解析前缀：强制解析触发即时生效，
        聊天命令名需重启。</div>
    </div>

    <div class="card">
      <h2>表情回应 <span class="badge">解析中 / 完成 / 失败 时贴在消息上的小表情（QQ/OneBot 生效）</span></h2>
      <div class="section-tip">点选表情图标或直接填 id：QQ 经典小表情编号（如 424/144/10060）或 unicode
        emoji 码点十进制（如 128064=👀、127881=🎉）。其它适配器始终用 unicode 回退，不受此项影响。</div>
      <table id="reactionTable"></table>
    </div>

    <div class="card">
      <h2>群聊列表 <span class="badge">实时读取（点击「刷新」查询各协议端）</span>
        <button id="btnRefreshGroups" style="margin-left:auto">刷新</button></h2>
      <div id="botsLine" class="section-tip"></div>
      <table id="grpTable"></table>
    </div>

    <div class="card">
      <h2>黑名单 <span class="badge">全局封禁：不解析 / 不响应功能指令</span></h2>
      <div style="display:flex; gap:8px; margin-bottom:8px;">
        <input type="text" id="blInput" placeholder="用户 ID" style="width:200px">
        <button class="primary" id="btnBlAdd">添加</button>
        <button class="danger" id="btnBlDel">移除</button>
      </div>
      <div id="blList"></div>
    </div>

    <div class="card">
      <h2>授权名单 <span class="badge">按用户 + 受控项授权；不勾选受控项 = 「全部受控项」</span>
        <button id="btnReloadUsers" style="margin-left:auto">刷新用户列表</button></h2>
      <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:8px;">
        <input type="text" id="grantUser" list="userDatalist" placeholder="用户 ID" style="width:180px">
        <datalist id="userDatalist"></datalist>
        <select id="grantScope" style="max-width:300px"><option value="">全局（合并全部在线群成员）</option></select>
        <button class="primary" id="btnGrant">授权</button>
        <button id="btnRevoke">撤销</button>
        <span id="grantUsersInfo" class="muted small"></span>
      </div>
      <div id="grantItemsBox" class="plat-grid" style="margin-bottom:4px"></div>
      <div class="section-tip">受控项覆盖：强制解析 / 各凭据登录命令。
        用户列表 = 所选范围群的成员（切换范围自动重新拉取）。</div>
      <div id="grantList" class="small"></div>
    </div>

  </div>
</div>

<dialog id="grpDlg">
  <h2 id="dlgTitle" style="margin-top:0">编辑群设置</h2>
  <div class="section-tip">勾选 = 该群关闭此平台（虚线灰 = 已被全局开关关闭，无需在此重复勾选）。</div>
  <div id="dlgPlats" class="plat-grid"></div>
  <label class="boolrow" style="margin:10px 0">
    <input type="checkbox" id="dlgSlides"> 抖音图文「逐项发送」模式（不勾 = 合成轮播视频，默认）
  </label>
  <div style="display:flex; gap:8px; margin-top:12px;">
    <button class="primary" id="dlgSave">保存</button>
    <button id="dlgAllOn">全部开启</button>
    <button id="dlgAllOff">全部关闭</button>
    <button class="danger" id="dlgDelete">删除本群定制</button>
    <button onclick="document.getElementById('grpDlg').close()">取消</button>
    <span id="dlgMsg" class="muted small" style="align-self:center"></span>
  </div>
</dialog>

<div id="toast"></div>

<script>
"use strict";
const $ = id => document.getElementById(id);
let META = null, GROUPS = null, dlgGroup = null;

/* 群名/群号等来自协议端与命令参数，属不可信数据：全部经 esc() 后再进 innerHTML。
   群名可被任意群主设置（可含 HTML），黑名单/授权 uid 可经聊天命令注入任意文本。 */
const esc = s => String(s ?? "").replace(/[&<>"']/g,
  c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));

function toast(msg, err) {
  const d = document.createElement("div");
  d.className = "toast " + (err ? "err" : "ok");
  d.textContent = msg;
  $("toast").appendChild(d);
  setTimeout(() => d.remove(), 3500);
}

async function api(path, method = "GET", body = null) {
  const token = localStorage.getItem("parser_admin_token") || "";
  const res = await fetch(`/parser/admin/api/${path}`, {
    method,
    headers: { "Authorization": "Bearer " + token,
               "Content-Type": "application/json" },
    body: body === null ? undefined : JSON.stringify(body),
  });
  if (res.status === 401 || res.status === 403) throw new Error("鉴权失败，请检查令牌");
  if (res.status === 429) throw new Error("失败次数过多，请 60 秒后重试");
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try { detail = (await res.json()).detail || detail; } catch {}
    throw new Error(detail);
  }
  return res.status === 204 ? null : res.json();
}

/* ── 连接 ─────────────────────────────────────────────── */
$("btnConnect").onclick = connect;
$("token").addEventListener("keydown", e => { if (e.key === "Enter") connect(); });

async function connect() {
  localStorage.setItem("parser_admin_token", $("token").value.trim());
  try {
    META = await api("meta");
    $("authCard").style.display = "none";
    $("content").style.display = "";
    renderAll();
    loadGroups();
    loadUsers(null);
  } catch (e) { toast(e.message, true); }
}

function renderAll() {
  renderMeta(); renderGlobal(); renderConfig(); renderReaction(); renderBlacklist(); renderGrants();
}

/* ── meta ─────────────────────────────────────────────── */
function renderMeta() {
  const bots = META.bots.map(b => `${b.self_id}(${b.adapter})`).join("、") || "无在线 bot";
  $("metaLine").textContent =
    `v${META.version} ｜ 在线 bot：${bots} ｜ 解析前缀：${META.info.parse_prefix || "(无)"}`;
}

/* ── 全局开关 ─────────────────────────────────────────── */
function renderGlobal() {
  const off = new Set(META.global_disabled);
  $("globalPlats").innerHTML = "";
  for (const p of META.platforms) {
    const el = document.createElement("span");
    const isOff = off.has(p.value);
    el.className = "chip" + (isOff ? " off" : "");
    el.title = p.has_parser ? "" : "（该平台暂无解析器实现）";
    el.innerHTML = `<span class="dot"></span>${esc(p.name)}`;
    el.onclick = async () => {
      try {
        await api("global", "PUT", { platform: p.value, enabled: isOff });
        META.global_disabled = isOff ? META.global_disabled.filter(x => x !== p.value)
                                     : [...META.global_disabled, p.value];
        renderGlobal(); refreshGroupFlags();
        toast(`${p.name} 全局${isOff ? "开启" : "关闭"}`);
      } catch (e) { toast(e.message, true); }
    };
    $("globalPlats").appendChild(el);
  }
}
$("btnGlobalAllOn").onclick = async () => {
  try { await api("global/all", "PUT", { enabled: true });
        META.global_disabled = []; renderGlobal(); refreshGroupFlags(); toast("已清空全局定制"); }
  catch (e) { toast(e.message, true); }
};
$("btnGlobalAllOff").onclick = async () => {
  if (!confirm("确认全局关闭所有平台的解析？（所有群聊生效，私聊不受影响）")) return;
  try { const r = await api("global/all", "PUT", { enabled: false });
        META.global_disabled = r.global_disabled; renderGlobal(); refreshGroupFlags(); toast("已全局关闭全部平台"); }
  catch (e) { toast(e.message, true); }
};

/* ── 运行时配置 ───────────────────────────────────────── */
const CFG_LABELS = {
  parser_reaction_enabled: ["解析状态表情回应", "resolving/done/fail 表情"],
  parser_append_url: ["结果附加原始 URL"],
  parser_need_forward_contents: ["媒体合并转发发送"],
  parser_need_upload: ["音频需上传"],
  parser_use_base64: ["媒体 base64 编码发送"],
  parser_pixivR18: ["Pixiv R18 内容"],
  parser_parse_coalesce: ["同链接并发请求合并"],
  parser_failure_retry_enabled: ["失败链接定时重试 (L2)"],
  parser_douyin_note_slideshow: ["抖音图文合成幻灯片视频"],
  parser_douyin_cdn_via_proxy: ["抖音 CDN 走代理"],
  parser_screenshot: ["短链截图兜底"],
  parser_screenshot_full_page: ["截图整页"],
  parser_max_size: ["媒体大小上限 (MB)"],
  parser_duration_maximum: ["媒体时长上限 (秒)"],
  parser_cache_max_size_mb: ["本地缓存容量上限 (MB，0 不限)"],
  parser_video_send_timeout: ["媒体后处理超时 (秒，0 不限)"],
  parser_parse_timeout: ["解析顶层超时 (秒，0 不限)"],
  parser_parse_retry_max: ["解析即时重试次数"],
  parser_parse_retry_delay: ["解析重试基础间隔 (秒)"],
  parser_failure_retry_max: ["失败重试最大次数"],
  parser_douyin_slideshow_per_image: ["幻灯片每图时长 (秒)"],
  parser_douyin_slideshow_max_duration: ["幻灯片总长上限 (秒)"],
  parser_douyin_slideshow_timeout: ["幻灯片合成超时 (秒)"],
  parser_rcache_ttl: ["结果缓存 TTL (秒)"],
  parser_api_task_ttl: ["API 任务记录保留 (秒)"],
  parser_api_media_quota_mb: ["API 媒体转存配额 (MB)"],
  parser_api_media_sig_ttl: ["API 媒体签名有效期 (秒)"],
  parser_force_prefix: ["解析前缀", "强制解析触发(如 par+链接)即时生效；聊天命令名(par授权 等)重启后用新前缀"],
  parser_tdl_ns: ["tdl 会话命名空间"],
  parser_bili_video_quality: ["B站视频画质上限"],
  parser_bili_video_codes: ["B站视频编码 (逗号分隔)", "可选 avc/av01/av1/hvc/hev 或成员名"],
  parser_rcache_skip_keywords: ["不参与结果缓存的关键字 (逗号分隔)", "按最终执行的 handler keyword 精确匹配"],
};

function renderConfig() {
  const tb = $("cfgTable");
  tb.innerHTML = "<tr><th>配置</th><th>当前值</th><th>状态</th><th style='width:260px'>修改</th></tr>";
  for (const [key, info] of Object.entries(META.config)) {
    if (info.type === "dict") continue;  // parser_reaction_emojis 走「表情回应」专用卡片
    const [label, hint] = CFG_LABELS[key] || [key];
    const tr = document.createElement("tr");
    let input = "";
    if (info.type === "bool") {
      input = `<input type="checkbox" id="cfg_${key}" ${info.value ? "checked" : ""}>`;
    } else if (info.type === "enum") {
      const opts = (info.options || []).map(o =>
        `<option value="${esc(o)}"${o === info.value ? " selected" : ""}>${esc(o)}</option>`).join("");
      input = `<select id="cfg_${key}">${opts}</select>`;
    } else if (info.type === "list") {
      input = `<input type="text" id="cfg_${key}" style="width:210px" value="${esc((info.value || []).join(", "))}">`;
    } else if (info.type === "string") {
      input = `<input type="text" id="cfg_${key}" style="width:150px" value="${esc(info.value ?? "")}">`;
    } else {
      input = `<input type="number" id="cfg_${key}" step="any" style="width:120px" value="${info.value}">`;
    }
    const state = info.overridden
      ? `<span class="tag">已覆盖</span> <span class="muted small">.env: ${esc(JSON.stringify(info.env_value))}</span>`
      : '<span class="muted small">.env</span>';
    tr.innerHTML = `<td title="${esc(hint || "")}">${esc(label)}<br><code class="muted small">${key}</code></td>
                    <td>${esc(JSON.stringify(info.value))}</td><td>${state}</td>
                    <td><div style="display:flex;gap:6px;align-items:center;">${input}
                      <button class="cfg-save" data-key="${key}">保存</button>
                      ${info.overridden ? `<button class="cfg-reset" data-key="${key}">恢复默认</button>` : ""}
                    </div></td>`;
    tr.querySelector(".cfg-save").addEventListener("click", () => saveCfg(key));
    const rb = tr.querySelector(".cfg-reset");
    if (rb) rb.addEventListener("click", () => resetCfg(key));
    tb.appendChild(tr);
  }
}
async function saveCfg(key) {
  const el = $(`cfg_${key}`);
  const info = META.config[key];
  let value;
  if (info.type === "bool") value = el.checked;
  else if (info.type === "enum") value = el.value;
  else if (info.type === "list") {
    value = el.value.split(/[,，、]/).map(s => s.trim()).filter(Boolean);
    if (!value.length) { toast("请输入至少一项", true); return; }
  }
  else if (info.type === "string") value = el.value.trim();
  else {
    if (el.value.trim() === "") { toast("请输入数值后再保存", true); return; }
    value = Number(el.value);
  }
  try {
    await api("config", "PUT", { [key]: value });
    await reloadMeta();
    toast(`${CFG_LABELS[key]?.[0] || key} 已保存并即时生效`);
  } catch (e) { toast(e.message, true); }
}
async function resetCfg(key) {
  try { await api("config", "DELETE", { keys: [key] });
        await reloadMeta(); toast(`${CFG_LABELS[key]?.[0] || key} 已回落 .env 值`); }
  catch (e) { toast(e.message, true); }
}
async function reloadMeta() {
  META = await api("meta");
  renderMeta(); renderGlobal(); renderConfig(); renderReaction(); renderBlacklist(); renderGrants();
  refreshGroupFlags();
}

/* ── 表情回应（parser_reaction_emojis 专用卡片） ───────── */
const REACTION_STATUSES = [["resolving", "解析中"], ["done", "完成"], ["fail", "失败"]];
/* 调色板：unicode emoji 图标，id = 码点十进制（NapCat set_msg_emoji_like 直接支持） */
const REACTION_PALETTE = ["👀", "🎉", "❌", "👍", "🔥", "✅", "😂", "😮", "🥳", "🌹", "💯", "🤔",
                          "😍", "😭", "🤡", "🙏"];
/* 经典小表情 id → 展示图标（仅收录默认三件套等可确认对应关系的；其余显示原始 id） */
const REACTION_CLASSIC_ICONS = { "424": "👀", "144": "🎉", "10060": "❌" };

function reactionIcon(id) {
  const n = Number(id);
  if (REACTION_CLASSIC_ICONS[id]) return REACTION_CLASSIC_ICONS[id];
  if (Number.isInteger(n) && n >= 128 && n <= 0x10ffff) {
    try { return String.fromCodePoint(n); } catch { /* 非法码点回落 */ }
  }
  return "";
}

function renderReaction() {
  const tb = $("reactionTable");
  const emojis = META.config["parser_reaction_emojis"];
  const cur = emojis && typeof emojis.value === "object" && emojis.value ? emojis.value : {};
  tb.innerHTML = "<tr><th>状态</th><th>当前</th><th>选择（点击图标）或填 id</th><th></th></tr>";
  for (const [status, label] of REACTION_STATUSES) {
    const id = String(cur[status] ?? "");
    const tr = document.createElement("tr");
    const icon = reactionIcon(id);
    const palette = REACTION_PALETTE.map(e => {
      const pid = String(e.codePointAt(0));
      return `<span class="chip" data-emoji="${e}" data-status="${status}"
                style="font-size:17px" title="id ${pid}">${e}</span>`;
    }).join("");
    tr.innerHTML = `<td>${label}</td>
      <td><span style="font-size:20px" id="re_icon_${status}">${icon || "?"}</span>
          <br><code class="muted small" id="re_id_${status}">${esc(id)}</code></td>
      <td><div style="display:flex;flex-wrap:wrap;gap:2px;align-items:center;">${palette}
        <input type="text" id="re_input_${status}" style="width:90px" value="${esc(id)}" placeholder="表情 id">
      </div></td>
      <td class="row-actions"><button class="re-save" data-status="${status}">保存</button></td>`;
    tr.querySelector(".re-save").addEventListener("click", () => saveReaction(status));
    tr.querySelectorAll(".chip").forEach(chip => chip.addEventListener("click", () => {
      $(`re_input_${status}`).value = chip.dataset.emoji.codePointAt(0);
      previewReaction(status);
    }));
    tr.querySelector("input").addEventListener("input", () => previewReaction(status));
    tb.appendChild(tr);
  }
}

function previewReaction(status) {
  const id = $(`re_input_${status}`).value.trim();
  const icon = reactionIcon(id);
  $(`re_icon_${status}`).textContent = icon || "?";
  $(`re_id_${status}`).textContent = id;
}

async function saveReaction(status) {
  const value = $(`re_input_${status}`).value.trim();
  if (!/^\d+$/.test(value)) { toast("表情 id 必须是数字（QQ 小表情编号或 unicode 码点）", true); return; }
  try {
    await api("config", "PUT", { parser_reaction_emojis: { [status]: value } });
    await reloadMeta();
    toast(`${REACTION_STATUSES.find(s => s[0] === status)?.[1] || status} 表情已更新`);
  } catch (e) { toast(e.message, true); }
}

/* ── 群列表 ───────────────────────────────────────────── */
$("btnRefreshGroups").onclick = loadGroups;

async function loadGroups() {
  $("btnRefreshGroups").disabled = true;
  try {
    GROUPS = await api("groups");
    renderBots(); renderGroups();
    renderGrantForm();  // 群列表到达后重建授权范围下拉，防 users 先到时停在「全局」唯一项
  } catch (e) { toast(e.message, true); }
  $("btnRefreshGroups").disabled = false;
}

function renderBots() {
  $("botsLine").innerHTML = GROUPS.bots.map(b =>
    `<span class="botline"><span class="${b.error ? "bad-text" : "ok-text"}">●</span>
     ${esc(b.self_id)} (${esc(b.adapter)}) — ${esc(b.error || `${b.groups} 个群`)}</span>`
  ).join("") || '<span class="muted">无在线 bot</span>';
}

function renderGroups() {
  const tb = $("grpTable");
  const gOff = new Set(META.global_disabled);
  tb.innerHTML = "<tr><th>群</th><th>bot</th><th>解析状态</th><th>抖音图文</th><th></th></tr>";
  if (!GROUPS.groups.length) {
    tb.innerHTML += '<tr><td colspan="5" class="muted">未查询到群（bot 未连接或不在任何群）</td></tr>';
    return;
  }
  for (const g of GROUPS.groups) {
    const tr = document.createElement("tr");
    const disabled = new Set(g.disabled);
    const effOff = [...g.disabled].filter(p => !gOff.has(p)).length;
    const effAllOn = effOff === 0;
    const name = g.name || `(离线群 ${g.group_id})`;
    const status = g.disabled.length === 0
      ? '<span class="ok-text">全部开启</span>'
      : (effAllOn && gOff.size ? '<span class="muted">仅全局关闭部分</span>'
         : `<span class="bad-text">关闭 ${effOff} 个</span>`);
    const chips = g.disabled.map(p =>
      `<span class="tag off${gOff.has(p) ? " global-off" : ""}">${esc(platName(p))}</span>`).join("")
      || '<span class="muted small">无定制</span>';
    tr.innerHTML = `<td>${esc(name)}<br><code class="muted small">${esc(g.group_key)}</code></td>
      <td>${g.bots.map(esc).join("<br>") || '<span class="muted">离线</span>'}</td>
      <td>${status}<div style="margin-top:2px">${chips}</div></td>
      <td>${g.slides_legacy ? '<span class="tag">逐项发送</span>' : '<span class="muted small">合成视频</span>'}</td>
      <td class="row-actions"><button data-key="${esc(g.group_key)}">编辑</button></td>`;
    tr.querySelector("button").addEventListener("click", () => openDlg(g.group_key));
    tb.appendChild(tr);
  }
}

function platName(v) {
  const p = (META.platforms || []).find(x => x.value === v);
  return p ? p.name : v;
}

/* 群行状态随全局开关变化联动刷新（数据已在 GROUPS 里，只重画） */
function refreshGroupFlags() {
  if (GROUPS) for (const g of GROUPS.groups) g.global_disabled = META.global_disabled;
  if (GROUPS) renderGroups();
}

/* ── 群编辑弹窗 ───────────────────────────────────────── */
function openDlg(groupKey) {
  dlgGroup = GROUPS.groups.find(g => g.group_key === groupKey);
  if (!dlgGroup) return;
  $("dlgTitle").textContent = `编辑群设置 — ${dlgGroup.name || dlgGroup.group_id} (${groupKey})`;
  const disabled = new Set(dlgGroup.disabled);
  const gOff = new Set(META.global_disabled);
  $("dlgPlats").innerHTML = "";
  for (const p of META.platforms) {
    const el = document.createElement("span");
    const isOff = disabled.has(p.value);
    const isGlobal = gOff.has(p.value);
    el.className = "chip" + (isOff ? " off" : "") + (isGlobal ? " global-off" : "");
    el.innerHTML = `<span class="dot"></span>${esc(p.name)}${isGlobal ? " (全局)" : ""}`;
    el.dataset.v = p.value;
    el.onclick = () => el.classList.toggle("off");
    $("dlgPlats").appendChild(el);
  }
  $("dlgSlides").checked = dlgGroup.slides_legacy;
  $("dlgMsg").textContent = "";
  $("grpDlg").showModal();
}
$("dlgAllOn").onclick = () => document.querySelectorAll("#dlgPlats .chip").forEach(c => c.classList.remove("off"));
$("dlgAllOff").onclick = () => document.querySelectorAll("#dlgPlats .chip").forEach(c => c.classList.add("off"));
$("dlgSave").onclick = async () => {
  if (!dlgGroup) return;
  const disabled = [...document.querySelectorAll("#dlgPlats .chip.off")].map(c => c.dataset.v);
  try {
    await api(`groups/${encodeURIComponent(dlgGroup.group_key)}`, "PUT",
              { disabled, slides_legacy: $("dlgSlides").checked });
    dlgGroup.disabled = disabled;
    dlgGroup.slides_legacy = $("dlgSlides").checked;
    renderGroups();
    $("grpDlg").close();
    toast("群设置已保存并即时生效");
  } catch (e) { $("dlgMsg").textContent = e.message; }
};
$("dlgDelete").onclick = async () => {
  if (!dlgGroup) return;
  const what = dlgGroup.online ? "bot 仍在该群，将恢复默认全开" : "离线残留将从群列表消失";
  if (!confirm(`删除群「${dlgGroup.name || dlgGroup.group_id}」的全部定制？\n（${what}；不会让 bot 退群）`)) return;
  try {
    await api(`groups/${encodeURIComponent(dlgGroup.group_key)}`, "DELETE");
    $("grpDlg").close();
    await loadGroups();
    toast("群定制已删除");
  } catch (e) { $("dlgMsg").textContent = e.message; }
};

/* ── 黑名单 ───────────────────────────────────────────── */
function renderBlacklist() {
  $("blList").innerHTML = META.blacklist.length
    ? META.blacklist.map(u => `<span class="tag off">${esc(u)}</span>`).join("")
    : '<span class="muted small">空</span>';
}
$("btnBlAdd").onclick = async () => {
  const u = $("blInput").value.trim(); if (!u) return;
  try { await api("blacklist", "PUT", { user_id: u, action: "add" });
        META.blacklist = [...META.blacklist, u].sort(); renderBlacklist();
        $("blInput").value = ""; toast(`已拉黑 ${u}`); }
  catch (e) { toast(e.message, true); }
};
$("btnBlDel").onclick = async () => {
  const u = $("blInput").value.trim(); if (!u) return;
  try { await api("blacklist", "PUT", { user_id: u, action: "remove" });
        META.blacklist = META.blacklist.filter(x => x !== u); renderBlacklist();
        $("blInput").value = ""; toast(`已解除 ${u}`); }
  catch (e) { toast(e.message, true); }
};

/* ── 授权名单（可写） ─────────────────────────────────── */
let USERS = null;

async function loadUsers(scope) {
  $("btnReloadUsers").disabled = true;
  $("grantUsersInfo").textContent = "加载中...";
  try {
    USERS = await api("users" + (scope ? `?group_key=${encodeURIComponent(scope)}` : ""));
    const n = (USERS.users || []).length;
    $("grantUsersInfo").textContent = `已加载 ${n} 人（${scope ? grantScopeLabel(scope) : "全部在线群成员"}）`;
    renderGrantForm();
  } catch (e) {
    $("grantUsersInfo").textContent = "加载失败";
    toast(e.message, true);
  }
  $("btnReloadUsers").disabled = false;
}
$("btnReloadUsers").onclick = () => loadUsers($("grantScope").value || null);
/* 范围切换 → 拉取该范围群的成员（全局 = 全部在线群成员合集） */
$("grantScope").addEventListener("change", () => loadUsers($("grantScope").value || null));

function renderGrantForm() {
  /* datalist：已有授权用户 + 协议端好友，均可见可选 */
  const gr = META.grants || { global: {}, groups: {} };
  const seen = new Set();
  const opts = [];
  const push = (uid, label) => {
    if (!uid || seen.has(uid)) return;
    seen.add(uid);
    opts.push(`<option value="${esc(uid)}">${esc(label || uid)}</option>`);
  };
  Object.keys(gr.global).forEach(uid => push(uid, uid));
  Object.values(gr.groups).forEach(d => Object.keys(d).forEach(uid => push(uid, uid)));
  (USERS?.users || []).forEach(u =>
    push(u.user_id, `${u.name || u.user_id}（${u.user_id}${u.groups?.length ? "，" + u.groups.join("/") : ""}）`));
  $("userDatalist").innerHTML = opts.join("");

  /* 受控项勾选框 */
  $("grantItemsBox").innerHTML = (META.grant_items || []).map(item =>
    `<label class="boolrow"><input type="checkbox" class="grant-item" value="${esc(item)}"> ${esc(item)}</label>`
  ).join("");

  /* 范围下拉：全局 + 已知群 */
  const scope = $("grantScope");
  const cur = scope.value;
  scope.innerHTML = '<option value="">全局（跨群生效）</option>' + (GROUPS?.groups || [])
    .map(g => `<option value="${esc(g.group_key)}">${esc(g.name || g.group_id)}（${esc(g.group_key)}）</option>`)
    .join("");
  if ([...scope.options].some(o => o.value === cur)) scope.value = cur;
}

function grantScopeLabel(key) {
  if (!key) return "全局";
  const g = (GROUPS?.groups || []).find(x => x.group_key === key);
  return g ? `${g.name || g.group_id}` : key;
}

function renderGrants() {
  renderGrantForm();
  const gr = META.grants || { global: {}, groups: {} };
  const revokeBtn = (uid, scope) =>
    `<button class="grant-revoke" data-uid="${esc(uid)}" data-scope="${esc(scope || "")}">撤销</button>`;
  const globalHtml = Object.entries(gr.global).map(([uid, items]) =>
    `<tr><td>全局</td><td>${esc(uid)}</td><td>${items.length ? esc(items.join("、")) : "全部受控项"}</td>
     <td>${revokeBtn(uid, "")}</td></tr>`).join("");
  const groupHtml = Object.entries(gr.groups).flatMap(([key, d]) =>
    Object.entries(d).map(([uid, items]) =>
      `<tr><td>${esc(grantScopeLabel(key))}<br><code class="muted small">${esc(key)}</code></td>
       <td>${esc(uid)}</td><td>${items.length ? esc(items.join("、")) : "全部受控项"}</td>
       <td>${revokeBtn(uid, key)}</td></tr>`)).join("");
  const body = globalHtml + groupHtml ||
    '<tr><td colspan="4" class="muted">暂无授权（聊天命令 par授权 与本页均可添加）</td></tr>';
  $("grantList").innerHTML =
    `<table><tr><th>范围</th><th>用户</th><th>受控项</th><th></th></tr>${body}</table>`;
  document.querySelectorAll(".grant-revoke").forEach(b =>
    b.addEventListener("click", () => revokeGrants(b.dataset.uid, b.dataset.scope || null, null)));
}

function grantFormValues() {
  const uid = $("grantUser").value.trim();
  const items = [...document.querySelectorAll(".grant-item:checked")].map(c => c.value);
  const scope = $("grantScope").value;
  return { uid, items, group_key: scope || null };
}

$("btnGrant").onclick = async () => {
  const { uid, items, group_key } = grantFormValues();
  if (!uid) { toast("请填用户 ID", true); return; }
  try {
    const resp = await api("grants", "PUT", { user_id: uid, items, group_key });
    await reloadMeta();
    const scope = group_key ? grantScopeLabel(group_key) : "全局";
    const what = items.length ? items.join("、") : "全部受控项";
    const hint = resp.blacklisted ? "（注意：该用户在黑名单，授权暂不生效）" : "";
    toast(`已授权 ${uid}（${scope}：${what}）${hint}`);
  } catch (e) { toast(e.message, true); }
};
$("btnRevoke").onclick = async () => {
  const { uid, items, group_key } = grantFormValues();
  if (!uid) { toast("请填用户 ID", true); return; }
  try {
    await api("grants", "DELETE", { user_id: uid, items: items.length ? items : null, group_key });
    await reloadMeta();
    toast(`已撤销 ${uid} 的授权`);
  } catch (e) { toast(e.message, true); }
};
async function revokeGrants(uid, group_key, items) {
  const scope = group_key ? grantScopeLabel(group_key) : "全局";
  if (!confirm(`撤销 ${uid} 在「${scope}」的授权？`)) return;
  try {
    await api("grants", "DELETE", { user_id: uid, items, group_key });
    await reloadMeta();
    toast(`已撤销 ${uid} 的授权（${scope}）`);
  } catch (e) { toast(e.message, true); }
}

/* ── 启动 ─────────────────────────────────────────────── */
/* 不支持 ?token= 预填：query string 会进 uvicorn 访问日志，等于 token 落盘。
   令牌只在页面手动粘贴一次，存 localStorage。 */
const saved = localStorage.getItem("parser_admin_token");
if (saved) { $("token").value = saved; connect(); }
</script>
</body>
</html>
"""
