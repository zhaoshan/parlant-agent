/*! parlant-agent web widget loader（阶段5 §5.8）
 * 用法：<script src="https://server/widget/loader.js" data-key="pk_xxx" data-user-id="u123"
 *        data-user-name="张三" async></script>
 * 或动态：window.ParlantWidgetConfig = { key, userId, userName }（脚本加载前设置）。
 * 职责：init（唯一跨域调用，Origin 头供域名白名单硬校验）→ 注入气泡 + iframe 面板。
 * 聊天流量全在 iframe（server 同源）内，本文件不参与消息收发。
 */
(function () {
  'use strict';
  if (window.__parlantWidgetLoaded) return;
  window.__parlantWidgetLoaded = true;

  var script = document.currentScript;
  var cfg = window.ParlantWidgetConfig || {};
  var key = cfg.key || (script && script.dataset.key) || '';
  var userId = cfg.userId || (script && script.dataset.userId) || '';
  var userName = cfg.userName || (script && script.dataset.userName) || '';
  if (!key) { console.warn('[parlant-widget] 缺少 data-key，未初始化'); return; }

  var serverBase = script ? new URL(script.src).origin : window.location.origin;
  var storeKey = 'parlant_widget_' + key;

  function lsGet() { try { return JSON.parse(localStorage.getItem(storeKey) || 'null'); } catch (e) { return null; } }
  function lsSet(v) { try { localStorage.setItem(storeKey, JSON.stringify(v)); } catch (e) {} }

  // 匿名访客兜底 id（业务方未传 userId 时）：稳定持久，刷新不换身份
  if (!userId) {
    try {
      userId = localStorage.getItem('parlant_widget_anon_id') || '';
      if (!userId) {
        userId = 'anon-' + Math.random().toString(36).slice(2, 10);
        localStorage.setItem('parlant_widget_anon_id', userId);
      }
    } catch (e) { userId = 'anon-tmp-' + Math.random().toString(36).slice(2, 8); }
  }

  var saved = lsGet() || {};
  // user 变了不复用旧会话（宿主站切换了登录账号）
  var resumeId = saved.userId === userId ? saved.sessionId : null;
  var resumeToken = saved.userId === userId ? saved.token : null;

  // Content-Type: text/plain → 浏览器"简单请求"免 preflight（server 端不挑 content-type 解析 JSON）
  fetch(serverBase + '/api/widget/init', {
    method: 'POST',
    headers: { 'Content-Type': 'text/plain' },
    body: JSON.stringify({
      key: key, user_id: userId, user_name: userName || null,
      resume_session_id: resumeId || null, resume_token: resumeToken || null,
    }),
  }).then(function (resp) {
    if (!resp.ok) {
      // 域名不在白名单 / key 无效 / 部署停用：静默不渲染（不在业务方页面弹错）
      console.warn('[parlant-widget] init 失败: HTTP ' + resp.status);
      return null;
    }
    return resp.json();
  }).then(function (data) {
    if (!data) return;
    lsSet({ sessionId: data.session_id, token: data.widget_token, userId: userId });
    render(data);
  }).catch(function (err) {
    console.warn('[parlant-widget] init 网络失败', err);
  });

  function render(data) {
    var a = data.appearance || {};
    var color = a.primary_color || '#4F46E5';
    var side = a.position === 'left' ? 'left' : 'right';

    var style = document.createElement('style');
    style.textContent =
      '.pw-bubble{position:fixed;bottom:20px;' + side + ':20px;width:56px;height:56px;border-radius:50%;' +
      'background:' + color + ';color:#fff;border:none;cursor:pointer;z-index:2147483000;' +
      'box-shadow:0 4px 14px rgba(0,0,0,.25);display:flex;align-items:center;justify-content:center;transition:transform .15s}' +
      '.pw-bubble:hover{transform:scale(1.06)}' +
      '.pw-bubble svg{width:26px;height:26px}' +
      '.pw-panel{position:fixed;bottom:88px;' + side + ':20px;width:380px;height:600px;max-height:calc(100vh - 120px);' +
      'border:none;border-radius:14px;box-shadow:0 12px 40px rgba(0,0,0,.28);z-index:2147483000;background:#fff;' +
      'opacity:0;pointer-events:none;transform:translateY(12px);transition:opacity .18s,transform .18s}' +
      '.pw-panel.pw-open{opacity:1;pointer-events:auto;transform:translateY(0)}';
    document.head.appendChild(style);

    var bubble = document.createElement('button');
    bubble.className = 'pw-bubble';
    bubble.setAttribute('aria-label', '在线客服');
    bubble.innerHTML =
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">' +
      '<path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"/></svg>';

    // 凭证走 hash（不进 server 访问日志 / Referer）
    var frameParams = encodeURIComponent(JSON.stringify({
      key: key,
      s: data.session_id,
      t: data.widget_token,
      userName: userName || '',
      a: a,
      resumed: !!data.resumed,
    }));
    var frame = document.createElement('iframe');
    frame.className = 'pw-panel';
    // 静态托管（vite public/ 按真实文件名服务）：必须带 .html 扩展名——
    // 无扩展名路径会落 SPA 兜底返回 index.html（iframe 变管理台主页，2026-12-01 实测）
    frame.src = serverBase + '/widget/frame.html#' + frameParams;
    frame.title = a.title || '在线客服';
    // 不加 sandbox：frame 与 API 同源是架构前提，双方均为自有代码

    var open = false;
    bubble.addEventListener('click', function () {
      open = !open;
      frame.classList.toggle('pw-open', open);
    });
    window.addEventListener('message', function (e) {
      if (e.origin !== serverBase || !e.data || e.data.pw !== true) return;
      if (e.data.type === 'close') { open = false; frame.classList.remove('pw-open'); }
    });

    document.body.appendChild(bubble);
    document.body.appendChild(frame);
  }
})();
