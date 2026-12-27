"""轻量状态网页：http://<本机IP>:9080/ 查看桥接是否成功、每台摄像头的地址、token 状态和最近日志。"""

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from webauth import COOKIE_NAME, WebAuth

_LOGIN_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>登录 · CMCC 摄像头桥接</title>
<style>
  :root { --bg:#f4f6f9; --card:#fff; --text:#1f2937; --muted:#6b7280; --line:#e5e7eb;
          --blue:#2563eb; --red:#dc2626; }
  @media (prefers-color-scheme: dark) {
    :root { --bg:#111827; --card:#1f2937; --text:#f3f4f6; --muted:#9ca3af; --line:#374151; }
  }
  * { box-sizing:border-box; }
  body { margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center; padding:20px;
         background:var(--bg); color:var(--text);
         font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif; }
  .card { width:100%; max-width:360px; background:var(--card); border:1px solid var(--line);
          border-radius:14px; padding:26px 24px; }
  h1 { font-size:19px; margin:0 0 6px; }
  .sub { color:var(--muted); font-size:13px; margin:0 0 20px; line-height:1.6; }
  label { display:block; font-size:13px; color:var(--muted); margin:0 0 6px; }
  input { width:100%; padding:10px 12px; margin-bottom:14px; border-radius:8px;
          border:1px solid var(--line); background:var(--bg); color:var(--text); font-size:14px; }
  button { width:100%; padding:10px; border:0; border-radius:8px; background:var(--blue);
           color:#fff; font-size:14px; cursor:pointer; }
  button:disabled { opacity:.6; cursor:default; }
  .msg { min-height:18px; margin-top:12px; font-size:13px; }
  .msg.err { color:var(--red); }
  .hint { color:var(--muted); font-size:12px; margin-top:14px; line-height:1.6; }
</style>
</head>
<body>
<form class="card" id="form">
  <h1>CMCC 摄像头桥接</h1>
  <p class="sub">请输入管理页账号密码后查看状态</p>
  <label for="user">账号</label>
  <input id="user" type="text" autocomplete="username" required autofocus>
  <label for="pass">密码</label>
  <input id="pass" type="password" autocomplete="current-password" required>
  <button id="btn" type="submit">登录</button>
  <div class="msg" id="msg"></div>
  <div class="hint">密码可在 docker/.env 的 BRIDGE_WEB_PASSWORD 设置；未设置时首次启动自动生成并保存到数据目录。</div>
</form>
<script>
const $ = id => document.getElementById(id);
$("form").addEventListener("submit", async function(e){
  e.preventDefault();
  const btn = $("btn"), msg = $("msg");
  btn.disabled = true; msg.textContent = ""; msg.className = "msg";
  try {
    const r = await fetch("/api/auth/login", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({user: $("user").value.trim(), password: $("pass").value})
    });
    const d = await r.json();
    if (r.ok && d.ok) { location.replace("/"); return; }
    msg.textContent = d.message || "登录失败"; msg.className = "msg err";
  } catch(err) { msg.textContent = "请求失败：" + err; msg.className = "msg err"; }
  btn.disabled = false;
});
</script>
</body>
</html>
"""

_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CMCC 摄像头桥接状态</title>
<style>
  :root { --bg:#f4f6f9; --card:#fff; --text:#1f2937; --muted:#6b7280; --line:#e5e7eb;
          --green:#16a34a; --amber:#d97706; --red:#dc2626; --blue:#2563eb; }
  @media (prefers-color-scheme: dark) {
    :root { --bg:#111827; --card:#1f2937; --text:#f3f4f6; --muted:#9ca3af; --line:#374151; }
  }
  * { box-sizing:border-box; }
  body { margin:0; overflow-x:hidden; background:var(--bg); color:var(--text);
         font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif; }
  .wrap { max-width:1120px; margin:0 auto; padding:20px 16px 40px; }
  header { display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; margin-bottom:16px; }
  h1 { font-size:20px; margin:0; }
  .pill { display:inline-flex; align-items:center; gap:6px; padding:4px 12px; border-radius:999px;
          font-size:13px; font-weight:600; background:#e5e7eb; color:#374151; white-space:nowrap; }
  .pill.ok { background:#dcfce7; color:#166534; }
  .pill.warn { background:#fef3c7; color:#92400e; }
  .pill.err { background:#fee2e2; color:#991b1b; }
  .dot { width:8px; height:8px; border-radius:50%; background:currentColor; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px 16px; }
  .card h2 { font-size:13px; margin:0 0 10px; color:var(--muted); font-weight:600; letter-spacing:.02em; }
  .sgrid { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(220px,100%),1fr)); gap:0 18px; }
  .row { display:flex; gap:8px; padding:4px 0; font-size:14px; line-height:1.5; align-items:flex-start; }
  .k { flex:0 0 96px; color:var(--muted); }
  .v { flex:1; min-width:0; overflow-wrap:anywhere; word-break:break-all; font-family:ui-monospace,Consolas,monospace; font-size:13px; }
  .v.big { font-size:14px; }
  .camgrid { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(360px,100%),1fr)); gap:14px; margin-bottom:14px; }
  .camgrid:empty { display:none; }
  .camhead { display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:6px; }
  .camhead h2 { margin:0; font-size:15px; color:var(--text); font-weight:600; }
  a { color:var(--blue); }
  button.copy { border:1px solid var(--line); background:transparent; color:var(--text);
                border-radius:6px; padding:1px 7px; font-size:12px; cursor:pointer; margin-left:6px; white-space:nowrap; }
  button.copy:hover { background:rgba(37,99,235,.1); }
  button.ghost { border:1px solid var(--line); background:transparent; color:var(--muted);
                 border-radius:8px; padding:5px 10px; font-size:12px; cursor:pointer; white-space:nowrap; }
  button.ghost:hover { color:var(--red); border-color:var(--red); }
  button.ghost:disabled { opacity:.6; cursor:default; }
  .logs { margin-top:14px; }
  .loginbox { display:flex; gap:8px; flex-wrap:wrap; align-items:center; }
  .loginbox input { flex:1 1 180px; min-width:150px; padding:8px 10px; border-radius:8px;
                    border:1px solid var(--line); background:var(--bg); color:var(--text); font-size:14px; }
  .loginbox button { padding:8px 18px; border:0; border-radius:8px; background:var(--blue); color:#fff;
                     font-size:14px; cursor:pointer; }
  .loginbox button:disabled { opacity:.6; cursor:default; }
  .ipbox { display:flex; gap:8px; flex-wrap:wrap; align-items:center; margin-top:8px; }
  .ipbox select, .ipbox input { flex:1 1 180px; min-width:150px; padding:8px 10px; border-radius:8px;
                    border:1px solid var(--line); background:var(--bg); color:var(--text); font-size:14px; }
  .ipbox button { padding:8px 18px; border:0; border-radius:8px; background:var(--blue); color:#fff;
                     font-size:14px; cursor:pointer; }
  .ipbox button:disabled { opacity:.6; cursor:default; }
  pre { background:#0b1220; color:#d1e7ff; border-radius:10px; padding:12px; height:300px; overflow:auto;
        font-size:12px; line-height:1.5; white-space:pre-wrap; word-break:break-all; margin:0; }
  .hint { color:var(--muted); font-size:12px; margin-top:10px; line-height:1.6; }
  .warnbox { background:#fef3c7; color:#92400e; border:1px solid #fcd34d; border-radius:10px;
             padding:10px 14px; margin-bottom:14px; font-size:13px; line-height:1.7; }
  @media (prefers-color-scheme: dark) { .warnbox { background:#3b2f12; color:#fcd34d; border-color:#78500f; } }
  .warnbox div + div { margin-top:4px; }
  .ok { color:var(--green); } .warn { color:var(--amber); } .err { color:var(--red); }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>CMCC 摄像头桥接状态</h1>
    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
      <span id="pill" class="pill"><span class="dot"></span><span id="pillText">加载中…</span></span>
      <button id="logoutBtn" class="ghost" onclick="doLogout()" style="display:none">退出和家亲账号 / 清空 token</button>
      <button id="lockBtn" class="ghost" onclick="doAuthLogout()" style="display:none">锁定管理页</button>
    </div>
  </header>

  <div id="warnBox" class="warnbox" style="display:none"></div>

  <div class="card" id="loginCard" style="display:none; margin-bottom:14px">
    <h2>登录和家亲 / 移动爱家（强制重新登录）</h2>
    <div class="hint" style="margin-top:0;margin-bottom:10px">输入手机号和密码登录一次，成功后 token 会保存到本地（含账号下所有摄像头），账号密码加密保存到本地，token 过期或重启后会自动重新登录，不用再填。退出登录会删除保存的凭据。</div>
    <div class="hint" style="margin-top:0;margin-bottom:10px">已登录但不推流 / token 过期 / 新增了摄像头：直接在这里输入账号密码强制重新登录即可，不用先点退出（不需要删除 token_cache.json）。</div>
    <div class="loginbox">
      <input id="loginPhone" type="tel" inputmode="numeric" placeholder="手机号" autocomplete="username">
      <input id="loginPass" type="password" placeholder="密码" autocomplete="current-password">
      <button id="loginBtn" onclick="doLogin()">登录并保存</button>
    </div>
    <div class="hint" id="loginMsg"></div>
    <div class="hint">密码只提交给本机桥接程序；页面仅限局域网使用，请勿暴露到公网。</div>
  </div>

  <div class="card" style="margin-bottom:14px">
    <h2>基本信息</h2>
    <div class="sgrid">
      <div class="row"><span class="k">本机 IP</span><span class="v big" id="hostIp">-</span></div>
      <div class="row"><span class="k">已运行</span><span class="v" id="uptime">-</span></div>
      <div class="row"><span class="k">启用摄像头</span><span class="v big" id="camCount">-</span></div>
      <div class="row"><span class="k">Token 缓存</span><span class="v big" id="tokSummary">-</span></div>
      <div class="row"><span class="k">编码方式</span><span class="v big" id="encoderNow">-</span></div>
    </div>
    <div class="ipbox">
      <select id="encoderSelect" aria-label="选择编码方式">
        <option value="soft">软编 libx264（CPU 转码，默认）</option>
        <option value="hard">硬编（核显：Windows QSV / Docker VAAPI）</option>
      </select>
      <button id="encoderBtn" onclick="doSetEncoder()">保存编码</button>
    </div>
    <div class="hint" id="encoderMsg">软编吃 CPU、兼容最好；硬编让核显解码+缩放+编码，CPU 占用大幅下降、更省电，画质同码率略差。切换后自动重启全部推流（约几秒中断），选择保存后重启不丢。硬编起不来会自动回退软编并在下方警告/摄像头卡片标明，不会黑屏。Docker 硬编需先在 compose 里透传 /dev/dri 并重建容器。对比资源：飞牛看容器 CPU%，Windows 看任务管理器 CPU 与 GPU 的 Video Encode。</div>
    <div class="ipbox">
      <select id="hostIpSelect" aria-label="选择本机 IP"></select>
      <input id="hostIpManual" type="text" inputmode="decimal" placeholder="手动填 IP（可选，优先于下拉）">
      <button id="hostIpBtn" onclick="doSetHostIp()">保存 IP</button>
    </div>
    <div class="hint" id="hostIpMsg">本机 IP 决定下方 RTSP / ONVIF / HLS / WebRTC 地址里的 IP。自动识别会排除代理 TUN 的 198.18 网段并优先真实局域网网卡；手动选择保存后全局使用、重启不丢。WebRTC ICE 候选需重启桥接后跟上。</div>
    <div class="hint">每台摄像头一条独立 RTSP 地址 + 一个独立 ONVIF 端口，EasyNVR 里每台分别添加一条通道。页面每 5 秒自动刷新，需登录访问，仅限局域网使用。</div>
  </div>

  <div id="camCards" class="camgrid"></div>
  <div class="card" id="noCam" style="display:none; margin-bottom:14px">
    <h2>摄像头</h2>
    <div class="hint" style="margin-top:0">还没有启用的摄像头：登录后会按 CMCC_CAM_INDEX（默认全部）自动列出账号下的摄像头。</div>
  </div>

  <div class="card" style="margin-bottom:14px">
    <h2>Token 状态</h2>
    <div class="row"><span class="k">缓存</span><span class="v big" id="tokStatus">-</span></div>
    <div class="row"><span class="k">保存时间</span><span class="v" id="tokSaved">-</span></div>
    <div class="row"><span class="k">账号</span><span class="v" id="tokPhone">-</span></div>
    <div class="row"><span class="k">video_token</span><span class="v" id="tokVideo">-</span></div>
    <div id="tokCams"></div>
    <div class="hint">这里只显示长度不显示完整 token。缓存无效时在状态页重新登录即可（或在 docker/.env 填账号密码）。账号下新增或删除了摄像头：点右上角「退出登录 / 清空 token」后再重新登录一次，桥接会按最新摄像头列表重新启用并分配地址。</div>
  </div>

  <div class="card logs">
    <h2>最近日志（自动刷新） <label class="hint"><input type="checkbox" id="autoScroll" checked> 自动滚动到底部</label></h2>
    <pre id="logBox">加载中…</pre>
  </div>
  <div class="hint">管理页需账号密码登录，仅限局域网访问，不要暴露到公网。</div>
</div>

<script>
function $(id){ return document.getElementById(id); }
function esc(s){ return String(s == null ? "" : s).replace(/[&<>"]/g, function(c){
  return ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"})[c]; }); }
let toastTimer = null;
function toast(msg){
  let el = $("toast");
  if (!el) { el = document.createElement("div"); el.id="toast";
    el.style.cssText="position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:#111827;color:#fff;padding:6px 14px;border-radius:8px;font-size:13px;opacity:.92;transition:opacity .3s;z-index:9";
    document.body.appendChild(el); }
  el.textContent = msg; el.style.opacity = "0.92";
  clearTimeout(toastTimer); toastTimer = setTimeout(function(){ el.style.opacity="0"; }, 1500);
}
function fallbackCopy(text){
  const ta = document.createElement("textarea"); ta.value = text;
  ta.style.cssText = "position:fixed;left:-9999px;top:0";
  document.body.appendChild(ta); ta.select();
  try { document.execCommand("copy"); toast("已复制"); } catch(e) { toast("复制失败，请手动复制"); }
  document.body.removeChild(ta);
}
function copyVal(text){
  if (!text) return;
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(function(){ toast("已复制"); }, function(){ fallbackCopy(text); });
    return;
  }
  fallbackCopy(text);
}
function fmtTime(ts){ return new Date(ts * 1000).toLocaleString("zh-CN", {hour12:false}); }
function fmtDur(sec){
  sec = Math.max(0, Math.floor(sec));
  const d = Math.floor(sec/86400), h = Math.floor(sec%86400/3600), m = Math.floor(sec%3600/60), s = sec%60;
  if (d) return d+"天 "+h+"小时 "+m+"分";
  if (h) return h+"小时 "+m+"分";
  if (m) return m+"分 "+s+"秒";
  return s+"秒";
}
function camCard(c, i){
  const alive = !!c.relay_alive, ok = !!c.stream_ok;
  const stateCls = ok ? "ok" : (alive ? "warn" : "err");
  const stateTxt = ok ? "正常推流" : (alive ? "重连中" : "推流未启动");
  const mode = c.relay_mode ? String(c.relay_mode).toUpperCase() : "-";
  const ptz = c.ptz_dir ? ("移动中（" + esc(c.ptz_dir) + "）") : "空闲";
  const errRow = c.last_error
    ? '<div class="row"><span class="k">最近错误</span><span class="v err">' + esc(c.last_error) + '</span></div>' : "";
  const portNote = c.onvif_port_shifted
    ? '<div class="row"><span class="k">端口提示</span><span class="v warn">ONVIF 端口 ' + esc(c.onvif_port_requested) + ' 被占用，已自动改用 ' + esc(c.onvif_port) + '（EasyNVR 请按这里的新端口填写）</span></div>' : "";
  const rtspNote = c.rtsp_port_conflict
    ? '<div class="row"><span class="k">端口提示</span><span class="v warn">RTSP 端口 ' + esc(c.rtsp_port || 8554) + ' 被其它程序占用，已降级为 MJPEG 模式（仅视频）</span></div>' : "";
  return '<div class="card cam">'
    + '<div class="camhead"><h2>' + esc(c.name || ("摄像头 " + (i + 1))) + '</h2>'
    + '<span class="pill ' + stateCls + '"><span class="dot"></span>' + stateTxt + '</span></div>'
    + '<div class="row"><span class="k">设备 ID</span><span class="v">' + esc(c.mac_id || "-") + '</span></div>'
    + '<div class="row"><span class="k">区域</span><span class="v">' + esc(c.base_url || "-") + '</span></div>'
    + '<div class="row"><span class="k">RTSP 拉流</span><span class="v"><span>' + esc(c.rtsp_url || "-") + '</span>'
    + '<button class="copy" data-copy="' + esc(c.rtsp_url || "") + '">复制</button></span></div>'
    + '<div class="row"><span class="k">ONVIF 设备</span><span class="v"><span>' + esc(c.onvif_url || "-") + '</span>'
    + '<button class="copy" data-copy="' + esc(c.onvif_url || "") + '">复制</button></span></div>'
    + '<div class="row"><span class="k">网页预览</span><span class="v"><a href="' + esc(c.webrtc_url || "#") + '/" target="_blank" rel="noopener">WebRTC 播放页</a> ｜ <a href="' + esc(c.hls_url || "#") + '/index.m3u8" target="_blank" rel="noopener">HLS 地址</a>（HLS 需 VLC 或浏览器插件，Chrome/Edge 自带播放器请用 WebRTC）</span></div>'
    + '<div class="row"><span class="k">推流</span><span class="v">' + esc(mode) + ' ｜ ffmpeg ' + (alive ? "运行中" : "未运行") + ' ｜ 编码 ' + esc(c.encoder_used || "-") + (c.encoder_fallback ? '（<span class="warn">硬编已回退软编</span>）' : "") + ' ｜ 云台 ' + ptz + '</span></div>'
    + '<div class="row"><span class="k">最近取流</span><span class="v">' + (c.last_live_ok_ts ? fmtTime(c.last_live_ok_ts) : "尚未成功") + '</span></div>'
    + '<div class="row"><span class="k">最近帧</span><span class="v">' + (c.last_frame_ts ? fmtTime(c.last_frame_ts) + (c.frame_age_sec != null ? "（" + Math.round(c.frame_age_sec) + " 秒前）" : "") : "尚无帧") + ' ｜ 视频模式 ' + esc(c.video_mode || "-") + (c.source_codec ? "（源 " + esc(c.source_codec) + "）" : "") + '</span></div>'
    + '<div class="row"><span class="k">自愈统计</span><span class="v">ffmpeg 重启 ' + esc(c.ffmpeg_restart_count ?? 0) + ' 次 ｜ 看门狗 kill ' + esc(c.watchdog_kills ?? 0) + ' 次 ｜ 保活返回码 ' + esc(c.last_keepalive_code || "-") + (c.keepalive_fail_streak ? '（连续失败 ' + esc(c.keepalive_fail_streak) + ' 次）' : "") + '</span></div>'
    + errRow
    + (c.ffmpeg_error ? '<div class="row"><span class="k">ffmpeg 错误</span><span class="v err">' + esc(c.ffmpeg_error) + '</span></div>' : "")
    + portNote
    + rtspNote
    + '</div>';
}
let lastCamSig = "";
$("camCards").addEventListener("click", function(ev){
  const btn = ev.target.closest ? ev.target.closest("button.copy") : null;
  if (btn && btn.dataset.copy) copyVal(btn.dataset.copy);
});
function render(d){
  const cams = d.cameras || [];
  const need = !!d.need_login;
  const pill = $("pill"), txt = $("pillText");
  // 强制重登入口：未登录、或已登录但没摄像头/推流不正常/有警告时都显示，不用先退出
  const showLogin = need || !cams.length || cams.some(function(c){ return !c.stream_ok; })
    || (d.warnings || []).length > 0;
  $("loginCard").style.display = showLogin ? "block" : "none";
  $("loginBtn").textContent = d.logged_in ? "强制重新登录" : "登录并保存";
  $("logoutBtn").style.display = d.logged_in ? "inline-block" : "none";
  $("lockBtn").style.display = d.auth_required ? "inline-block" : "none";
  const warns = d.warnings || [];
  const wb = $("warnBox");
  if (warns.length) {
    wb.innerHTML = warns.map(function(w){ return '<div>⚠ ' + esc(w) + '</div>'; }).join("");
    wb.style.display = "block";
  } else {
    wb.innerHTML = "";
    wb.style.display = "none";
  }
  const lm = $("loginMsg");
  if (showLogin && !need && d.login_error && !lm.dataset.busy && !lm.dataset.done) {
    lm.textContent = d.login_error; lm.className = "hint err";
  }
  if (need) {
    if (d.login_error && !lm.dataset.busy && !lm.dataset.done) { lm.textContent = d.login_error; lm.className = "hint err"; }
    if (cams.length) {
      pill.className = "pill warn";
      txt.textContent = "请登录一次以启用全部摄像头";
    } else {
      pill.className = "pill err";
      txt.textContent = "未登录（请在下方输入账号密码）";
    }
  } else if (!cams.length) {
    pill.className = "pill warn";
    txt.textContent = "正在启动取流…";
  } else {
    const okN = cams.filter(function(c){ return c.stream_ok; }).length;
    if (okN === cams.length) { pill.className = "pill ok"; txt.textContent = "桥接正常（" + cams.length + " 路）"; }
    else if (okN > 0) { pill.className = "pill warn"; txt.textContent = "部分正常（" + okN + "/" + cams.length + " 路）"; }
    else if (cams.some(function(c){ return c.relay_alive; })) { pill.className = "pill warn"; txt.textContent = "正在取流/重连"; }
    else { pill.className = "pill err"; txt.textContent = "推流未启动"; }
  }
  const srcTxt = {saved:"（已保存选择）", env:"（环境变量）", auto:"（自动识别）"}[d.host_ip_source] || "";
  $("hostIp").textContent = (d.host_ip || "-") + srcTxt;
  renderHostIpOptions(d);
  renderEncoder(d);
  $("uptime").textContent = fmtDur(d.uptime || 0);
  $("camCount").textContent = cams.length ? (cams.length + " 台") : "0 台";

  const tk = d.token || {};
  const tsum = $("tokSummary");
  tsum.textContent = tk.valid ? ("有效（" + (tk.camera_count || 0) + " 台摄像头）") : "无效/缺失";
  tsum.className = "v big " + (tk.valid ? "ok" : "err");

  const sig = JSON.stringify(cams);
  if (sig !== lastCamSig) {
    lastCamSig = sig;
    $("camCards").innerHTML = cams.map(camCard).join("");
  }
  $("noCam").style.display = cams.length ? "none" : "block";

  const ts = $("tokStatus");
  ts.textContent = tk.valid ? ("有效（" + (tk.camera_count || 0) + " 台摄像头）") : "无效/缺失";
  ts.className = "v big " + (tk.valid ? "ok" : "err");
  $("tokSaved").textContent = tk.saved_at ? (tk.saved_time + "（" + tk.age_text + "）") : "-";
  $("tokPhone").textContent = tk.phone || "-";
  $("tokVideo").textContent = tk.video_token_len ? ("len=" + tk.video_token_len) : "(空)";
  const tcs = (tk.cameras || []).map(function(x){
    const val = x.jwtoken_len ? ("jwtoken len=" + x.jwtoken_len + " " + esc(x.jwtoken_head || "")) : "(空)";
    return '<div class="row"><span class="k">' + esc(x.name || "摄像头") + '</span><span class="v' + (x.valid ? "" : " err") + '">' + val + '</span></div>';
  }).join("");
  $("tokCams").innerHTML = tcs;

  const box = $("logBox");
  const logs = d.logs || [];
  const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  box.textContent = logs.join("\n") || "(暂无日志)";
  if ($("autoScroll").checked && nearBottom) box.scrollTop = box.scrollHeight;
}
let lastIpSig = "";
function renderHostIpOptions(d){
  const sel = $("hostIpSelect");
  const cands = d.host_ip_candidates || [];
  const sig = JSON.stringify([d.host_ip, d.host_ip_source, cands]);
  if (sig === lastIpSig) return;   // 5 秒刷新不重建，避免冲掉用户正在选的值
  lastIpSig = sig;
  const cur = d.host_ip || "";
  let html = '<option value="auto">自动识别（排除代理 198.18）</option>';
  const list = cands.slice();
  if (cur && list.indexOf(cur) < 0) list.unshift(cur);   // 已保存但不在当前网卡列表也显示
  list.forEach(function(ip){
    const note = (cands.indexOf(ip) < 0) ? "（不在当前网卡列表）" : "";
    html += '<option value="' + esc(ip) + '">' + esc(ip) + note + '</option>';
  });
  sel.innerHTML = html;
  sel.value = (d.host_ip_source === "saved" && cur) ? cur : "auto";
}
let lastEncoderSig = "";
function renderEncoder(d){
  const enc = d.encoder || "soft";
  const hw = d.encoder_hw_label || "";
  const sig = JSON.stringify([enc, d.encoder_source, hw, d.encoder_hw_device_ok]);
  const src = {saved:"（已保存选择）", env:"（环境变量）", default:"（默认）"}[d.encoder_source] || "";
  $("encoderNow").textContent = (enc === "hard" ? ("硬编 " + hw + "（核显）") : "软编 libx264（CPU）") + src
    + (enc === "hard" && d.encoder_hw_device_ok === false ? " ⚠ 容器内无 /dev/dri" : "");
  if (sig === lastEncoderSig) return;   // 刷新不重建，避免冲掉用户正在选的值
  lastEncoderSig = sig;
  $("encoderSelect").value = enc;
}
async function doSetEncoder(){
  const enc = $("encoderSelect").value;
  const btn = $("encoderBtn"), msg = $("encoderMsg");
  btn.disabled = true;
  try {
    const r = await fetch("/api/encoder", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({encoder: enc})
    });
    const d = await r.json();
    msg.textContent = d.message || (d.ok ? "已保存" : "保存失败");
    msg.className = "hint " + (d.ok ? "ok" : "err");
    if (d.ok) { lastEncoderSig = ""; lastCamSig = ""; toast("编码方式已切换，推流重启中"); }
  } catch(e) {
    msg.textContent = "请求失败：" + e; msg.className = "hint err";
  }
  btn.disabled = false;
  tick();
}
async function doSetHostIp(){
  const manual = $("hostIpManual").value.trim();
  const ip = manual || $("hostIpSelect").value;
  const btn = $("hostIpBtn"), msg = $("hostIpMsg");
  btn.disabled = true;
  try {
    const r = await fetch("/api/host-ip", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({ip: ip})
    });
    const d = await r.json();
    msg.textContent = d.message || (d.ok ? "已保存" : "保存失败");
    msg.className = "hint " + (d.ok ? "ok" : "err");
    if (d.ok) { $("hostIpManual").value = ""; lastIpSig = ""; lastCamSig = ""; toast("本机 IP 已更新"); }
  } catch(e) {
    msg.textContent = "请求失败：" + e; msg.className = "hint err";
  }
  btn.disabled = false;
  tick();
}
async function doLogin(){
  const phone = $("loginPhone").value.trim();
  const password = $("loginPass").value;
  const btn = $("loginBtn"), msg = $("loginMsg");
  if (!phone || !password) { msg.textContent = "请输入手机号和密码"; msg.className = "hint err"; delete msg.dataset.done; return; }
  btn.disabled = true;
  msg.dataset.busy = "1"; delete msg.dataset.done;
  msg.textContent = "正在登录，请稍候（可能需要几秒）…"; msg.className = "hint";
  try {
    const r = await fetch("/api/login", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({phone: phone, password: password})
    });
    const d = await r.json();
    if (d.ok) {
      msg.textContent = d.message || "登录成功"; msg.className = "hint ok";
      msg.dataset.done = "1";
      $("loginPass").value = "";
    } else {
      msg.textContent = d.message || "登录失败"; msg.className = "hint err";
    }
  } catch(e) {
    msg.textContent = "请求失败：" + e; msg.className = "hint err";
  }
  delete msg.dataset.busy;
  btn.disabled = false;
  tick();
}
async function doLogout(){
  if (!confirm("退出登录会停止所有摄像头推流和 ONVIF 服务，并清空本地 token 缓存（token_cache.json 保留为空，不用手动删除）。之后需要重新输入账号密码登录。确定继续？")) return;
  const btn = $("logoutBtn"), msg = $("loginMsg");
  btn.disabled = true;
  try {
    const r = await fetch("/api/logout", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: "{}"
    });
    const d = await r.json();
    if (d.ok) {
      $("loginPass").value = "";
      msg.textContent = d.message || "已退出登录"; msg.className = "hint ok";
      delete msg.dataset.done; delete msg.dataset.busy;
      lastCamSig = "";
      toast("已退出登录并清空 token");
    } else {
      msg.textContent = d.message || "退出登录失败"; msg.className = "hint err";
      toast(d.message || "退出登录失败");
    }
  } catch(e) {
    toast("请求失败：" + e);
  }
  btn.disabled = false;
  tick();
}
async function doAuthLogout(){
  try {
    await fetch("/api/auth/logout", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: "{}"
    });
  } catch(e) {}
  location.replace("/");
}
async function tick(){
  if (document.hidden) return;
  try {
    const r = await fetch("/api/status", {cache:"no-store"});
    if (r.status === 401) { location.replace("/"); return; }
    const d = await r.json();
    render(d);
  } catch(e) {
    $("pill").className = "pill err";
    $("pillText").textContent = "无法连接桥接进程";
  }
}
tick();
setInterval(tick, 5000);
</script>
</body>
</html>
"""


class _Server(ThreadingHTTPServer):
    """Windows 上 SO_REUSEADDR 会允许重复绑定已占用端口，导致占用检测失效，所以 Windows 关掉它。"""
    daemon_threads = True
    allow_reuse_address = (os.name != "nt")


class _Handler(BaseHTTPRequestHandler):
    """HTTP 路由：鉴权只在 _authed() 一处判定；/healthz 与 /api/auth/login 为白名单。"""

    server_version = "CMCCBridgeStatus/2.0"

    def log_message(self, fmt, *args):
        pass

    # ── 通用 helper ─────────────────────────────────────────
    def _auth(self):
        return getattr(self.server, "web_auth", None)

    def _authed(self):
        auth = self._auth()
        if auth is None or not auth.enabled:
            return True
        return auth.valid_session(WebAuth.session_from_cookie(self.headers.get("Cookie")))

    def _client_ip(self):
        return self.client_address[0] if self.client_address else "?"

    def _send(self, code, body, content_type, extra_headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, obj, extra_headers=None):
        self._send(code, json.dumps(obj, ensure_ascii=False),
                   "application/json; charset=utf-8", extra_headers)

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(min(max(length, 0), 4096)) if length > 0 else b""
        try:
            return json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return {}

    def _deny(self):
        self._json(401, {"ok": False, "auth_required": True, "message": "请先登录管理页"})

    # ── GET ─────────────────────────────────────────────────
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            self._send(200, b"ok", "text/plain")
            return
        if path == "/api/auth/status":
            auth = self._auth()
            self._json(200, {"auth_required": bool(auth and auth.enabled),
                             "authenticated": self._authed()})
            return
        if not self._authed():
            if path in ("/", "/index.html"):
                self._send(200, _LOGIN_PAGE, "text/html; charset=utf-8")
            else:
                self._deny()
            return
        if path in ("/", "/index.html"):
            self._send(200, _PAGE, "text/html; charset=utf-8")
        elif path == "/api/status":
            try:
                auth = self._auth()
                state = dict(self.server.get_state() or {})
                state["logs"] = (self.server.get_logs() or [])[-150:]
                state["auth_required"] = bool(auth and auth.enabled)
                state["now"] = time.time()
                self._json(200, state)
            except Exception as e:
                self._json(500, {"error": str(e)})
        else:
            self.send_response(404)
            self.end_headers()

    # ── POST ────────────────────────────────────────────────
    def do_POST(self):
        path = self.path.split("?", 1)[0]
        payload = self._read_json()
        # 管理页登录/登出独立路径；/api/login、/api/logout 保留给和家亲账号
        if path == "/api/auth/login":
            self._handle_auth_login(payload)
            return
        if not self._authed():
            self._deny()
            return
        if path == "/api/auth/logout":
            self._handle_auth_logout()
        elif path in ("/api/login", "/api/logout", "/api/host-ip", "/api/encoder"):
            self._handle_bridge_api(path, payload)
        else:
            self.send_response(404)
            self.end_headers()

    def _handle_auth_login(self, payload):
        auth = self._auth()
        if auth is None or not auth.enabled:
            self._json(200, {"ok": True})
            return
        ip = self._client_ip()
        if not auth.allow_attempt(ip):
            self._json(429, {"ok": False, "message": "尝试次数过多，请 1 分钟后再试"})
            return
        if not auth.verify(payload.get("user"), payload.get("password")):
            auth.record_failure(ip)
            self._json(401, {"ok": False, "message": "账号或密码不正确"})
            return
        auth.clear_failures(ip)
        sid = auth.issue_session()
        cookie = (f"{COOKIE_NAME}={sid}; Path=/; HttpOnly; SameSite=Lax; "
                  f"Max-Age={int(auth.session_ttl)}")
        self._json(200, {"ok": True}, {"Set-Cookie": cookie})

    def _handle_auth_logout(self):
        auth = self._auth()
        if auth is not None:
            auth.revoke_session(WebAuth.session_from_cookie(self.headers.get("Cookie")))
        cookie = f"{COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
        self._json(200, {"ok": True}, {"Set-Cookie": cookie})

    def _handle_bridge_api(self, path, payload):
        key = {"login": "login_handler", "logout": "logout_handler",
               "host-ip": "host_ip_handler",
               "encoder": "encoder_handler"}[path.rsplit("/", 1)[-1]]
        handler = getattr(self.server, key, None)
        if handler is None:
            result = {"ok": False, "message": "当前未启用该操作"}
        else:
            try:
                if path == "/api/login":
                    result = handler(payload.get("phone", ""), payload.get("password", ""))
                elif path == "/api/host-ip":
                    result = handler(payload.get("ip", ""))
                elif path == "/api/encoder":
                    result = handler(payload.get("encoder", ""))
                else:
                    result = handler()
            except Exception as e:
                result = {"ok": False, "message": str(e)[:200]}
        self._json(200, result)


def start_web_server(host, port, get_state, get_logs, max_fallback=10, display_host=None,
                     login_handler=None, logout_handler=None, host_ip_handler=None,
                     encoder_handler=None, web_auth=None):
    """启动状态网页服务；端口被占用时自动尝试 port-1 ... port-max_fallback。"""
    actual = int(port)
    shown = display_host or (host if host not in ("0.0.0.0", "", None) else "127.0.0.1")
    while actual >= int(port) - max_fallback:
        try:
            srv = _Server((host, actual), _Handler)
            srv.get_state = get_state
            srv.get_logs = get_logs
            srv.login_handler = login_handler
            srv.logout_handler = logout_handler
            srv.host_ip_handler = host_ip_handler
            srv.encoder_handler = encoder_handler
            srv.web_auth = web_auth
            mode = "需登录" if (web_auth and web_auth.enabled) else "免登录"
            print(f"状态页: http://{shown}:{actual}/ （{mode}；浏览器打开可看地址、token、推流和日志）")
            srv.serve_forever()
            return actual
        except OSError as e:
            print(f"状态页端口 {actual} 被占用({e})，尝试 {actual - 1}")
            actual -= 1
    print("状态页启动失败：没有可用端口")
    return None


def start_web_server_thread(host, port, get_state, get_logs, display_host=None,
                            login_handler=None, logout_handler=None, host_ip_handler=None,
                            encoder_handler=None, web_auth=None):
    t = threading.Thread(
        target=start_web_server,
        args=(host, port, get_state, get_logs, 10, display_host,
              login_handler, logout_handler, host_ip_handler, encoder_handler, web_auth),
        daemon=True,
    )
    t.start()
    return t
