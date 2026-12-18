/* 早晚安~ 面板前端。优先走宿主插件页 bridge，兜底为直连扩展接口。 */
(function () {
  "use strict";
  var PLUGIN = "astrbot_plugin_mingzao_miao";
  var API_PREFIX = "panel";
  var HTTP_BASES = [
    "/api/v1/plugins/extensions/" + PLUGIN + "/panel",
    "/api/plug/" + PLUGIN + "/panel"
  ];
  var state = { year: new Date().getFullYear(), month: new Date().getMonth() + 1, scope: "" };
  var bridge = window.AstrBotPluginView || window.AstrBotPluginPage || null;

  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function storeGet(k, d) {
    try { var v = localStorage.getItem("mzpanel:" + k); return v == null ? d : JSON.parse(v); }
    catch (e) { return d; }
  }
  function storeSet(k, v) {
    try { localStorage.setItem("mzpanel:" + k, JSON.stringify(v)); } catch (e) {}
  }
  function toast(msg, kind) {
    var wrap = $("toasts");
    if (!wrap) return;
    var el = document.createElement("div");
    el.className = "toast " + (kind || "");
    el.textContent = String(msg);
    wrap.appendChild(el);
    setTimeout(function () { el.style.opacity = "0"; }, 3200);
    setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 3800);
  }
  function token() { return String(storeGet("token", "") || "").trim(); }
  function scopeParam() { return state.scope ? { scope: state.scope } : {}; }
  function paramsWithToken(params) {
    var out = {};
    Object.keys(params || {}).forEach(function (k) {
      if (params[k] !== "" && params[k] != null) out[k] = params[k];
    });
    if (token()) out.token = token();
    return out;
  }
  function unwrap(data) {
    if (typeof data === "string") {
      try { data = JSON.parse(data); } catch (e) { return data; }
    }
    if (data && typeof data === "object") {
      if (data.status === "error") {
        var err = new Error(data.message || "接口返回错误");
        throw err;
      }
      if (data.ok === false) {
        var err2 = new Error(data.error || "接口返回错误");
        err2.code = data.code;
        throw err2;
      }
      if (data.ok === true && Object.prototype.hasOwnProperty.call(data, "data")) {
        return data.data;
      }
    }
    return data;
  }
  async function httpReq(path, params, body) {
    var qs = "";
    var p = paramsWithToken(params);
    var parts = Object.keys(p).map(function (k) {
      return encodeURIComponent(k) + "=" + encodeURIComponent(p[k]);
    });
    if (parts.length) qs = "?" + parts.join("&");
    var lastError = null;
    for (var i = 0; i < HTTP_BASES.length; i++) {
      try {
        var init = {
          method: body === undefined ? "GET" : "POST",
          credentials: "same-origin",
          cache: "no-store"
        };
        if (body !== undefined) {
          init.headers = { "Content-Type": "application/json" };
          init.body = JSON.stringify(Object.assign({}, body, token() ? { token: token() } : {}));
        }
        var response = await fetch(HTTP_BASES[i] + "/" + path + qs, init);
        var data = null;
        try { data = await response.json(); } catch (e2) { data = null; }
        if (!data) throw new Error("HTTP " + response.status);
        return unwrap(data);
      } catch (error) {
        lastError = error;
      }
    }
    throw lastError || new Error("请求失败");
  }
  async function api(path, params, body) {
    if (bridge && typeof bridge.apiGet === "function") {
      try {
        var data = body === undefined
          ? await bridge.apiGet(API_PREFIX + "/" + path, paramsWithToken(params))
          : await bridge.apiPost(
              API_PREFIX + "/" + path,
              Object.assign({}, body, token() ? { token: token() } : {})
            );
        return unwrap(data);
      } catch (e) {
        if (e && e.code === 401) throw e;
        // bridge 不可用时退回直连；仍然失败则把 bridge 的错误抛给上层
        try { return await httpReq(path, params, body); } catch (e2) { throw e; }
      }
    }
    return httpReq(path, params, body);
  }
  function kpi(k, v, accent) {
    return '<div class="kpi"><div class="k-label">' + esc(k) +
      '</div><div class="k-val' + (accent ? " accent" : "") + '">' + esc(v) + "</div></div>";
  }
  function failBox(id, err) {
    var box = $(id);
    if (!box) return;
    var msg = (err && err.message) || String(err || "加载失败");
    if (String(msg).indexOf("口令") >= 0) msg += "——在右上角填入口令后再试";
    box.innerHTML = '<div class="hint warn">' + esc(msg) + "</div>";
  }

  // 总览
  async function loadOverview() {
    try {
      var x = await api("overview");
      $("ver").textContent = "v" + (x.version || "0.2.0");
      $("overview").innerHTML =
        kpi("早安记录", x.morning || 0, true) +
        kpi("晚安记录", x.night || 0) +
        kpi("闭合会话", x.closed || 0) +
        kpi("进行中", x.open || 0) +
        kpi("随手记", x.notes || 0) +
        kpi("连续记录", (x.streak || 0) + " 天") +
        kpi("累计天数", x.recorded_days || 0);
      $("greetHint").textContent = x.greeting_enabled
        ? ("定时问候已开启 · " + (x.next_greeting || "今天没有待发送的计划"))
        : "定时问候未开启（配置项 greeting_enabled）";
    } catch (e) { failBox("overview", e); $("greetHint").textContent = ""; }
  }

  // 随手记
  async function loadNotes() {
    try {
      var params = Object.assign({ limit: 100 }, scopeParam());
      var x = await api("notes", params);
      var rows = (x && x.notes) || [];
      if (!rows.length) { $("notes").innerHTML = '<div class="hint">还没有随手记，记一笔试试。</div>'; return; }
      var h = "<table><tr><th>日期</th><th>会话</th><th>用户</th><th>心情</th><th>内容</th><th>操作</th></tr>";
      rows.forEach(function (r) {
        h += "<tr><td>" + esc(r.day_key) + "</td><td>" + esc(r.scope) + "</td><td>" +
          esc(r.user_id || "-") + "</td><td>" + esc(r.mood || "-") + "</td><td>" +
          esc(r.content) + '</td><td><button class="btn mini" data-del-note="' +
          esc(r.id) + '">删除</button></td></tr>';
      });
      $("notes").innerHTML = h + "</table>";
    } catch (e) { failBox("notes", e); }
  }

  // 会话
  async function loadSessions() {
    try {
      var params = Object.assign({ limit: 100 }, scopeParam());
      var x = await api("sessions", params);
      var rows = (x && x.sessions) || [];
      if (!rows.length) { $("sessions").innerHTML = '<div class="hint">还没有早晚安会话。</div>'; return; }
      var h = "<table><tr><th>ID</th><th>日期</th><th>会话</th><th>用户</th><th>晚安</th><th>早安</th><th>时长</th><th>状态</th><th>操作</th></tr>";
      rows.forEach(function (r) {
        var cls = r.state === "closed" ? "" : " ab";
        h += "<tr><td>#" + esc(r.id) + "</td><td>" + esc(r.day_key) + "</td><td>" +
          esc(r.scope) + "</td><td>" + esc(r.user_id || "-") + "</td><td>" +
          esc(fmt(r.night_at)) + "</td><td>" + esc(fmt(r.morning_at)) + "</td><td>" +
          (r.sleep_hours != null ? Number(r.sleep_hours) + "h" : "-") +
          '</td><td><span class="pill' + cls + '">' + esc(r.state) +
          '</span></td><td><button class="btn mini" data-fix-session="' + esc(r.id) +
          '" data-sleep="' + (r.sleep_hours != null ? esc(r.sleep_hours) : "") +
          '">修正</button> <button class="btn mini danger" data-del-session="' +
          esc(r.id) + '">删除</button></td></tr>';
      });
      $("sessions").innerHTML = h + "</table>";
    } catch (e) { failBox("sessions", e); }
  }
  function fmt(ts) {
    if (!ts) return "-";
    var d = new Date(ts * 1000);
    return ("0" + d.getHours()).slice(-2) + ":" + ("0" + d.getMinutes()).slice(-2);
  }

  // 统计
  async function loadStats() {
    try {
      var params = Object.assign({ days: 30 }, scopeParam());
      var x = (await api("stats", params)) || {};
      $("stats").innerHTML =
        kpi("30天闭合", x.closed || 0, true) +
        kpi("平均睡眠", (x.avg_sleep_hours || 0) + "h") +
        kpi("活跃用户", (x.top_users || []).length);
      var users = x.top_users || [];
      if (!users.length) {
        $("statsTop").innerHTML = '<div class="hint">近 30 天还没有闭合记录。</div>';
      } else {
        var h = "<table><tr><th>用户</th><th>闭合次数</th></tr>";
        users.forEach(function (u) {
          h += "<tr><td>" + esc(u.user_id) + "</td><td>" + esc(u.count) + "</td></tr>";
        });
        $("statsTop").innerHTML = h + "</table>";
      }
    } catch (e) { failBox("stats", e); }
  }

  // 时光胶囊热力图
  async function loadCalendar() {
    var y = state.year, m = state.month;
    $("monthLabel").textContent = y + " 年 " + m + " 月";
    try {
      var params = Object.assign({ year: y, month: m }, scopeParam());
      var x = await api("heatmap", params);
      var map = {};
      ((x && x.days) || []).forEach(function (r) { map[r.day] = r; });
      var first = new Date(y, m - 1, 1);
      var start = first.getDay();
      var total = new Date(y, m, 0).getDate();
      var h = ["日", "一", "二", "三", "四", "五", "六"].map(function (t) {
        return '<div class="cal-head">' + t + "</div>";
      }).join("");
      for (var i = 0; i < start; i++) h += '<div class="cal-cell"></div>';
      for (var day = 1; day <= total; day++) {
        var key = y + "-" + ("0" + m).slice(-2) + "-" + ("0" + day).slice(-2);
        var row = map[key] || { sessions: 0, notes: 0, score: 0 };
        var s = row.score || 0;
        var lv = s === 0 ? 0 : s === 1 ? 1 : s <= 3 ? 2 : 3;
        h += '<div class="cal-cell cal-day l' + lv + '" title="' + esc(key) + "：早晚安 " +
          row.sessions + " 次，随手记 " + row.notes + ' 条">' + day + "</div>";
      }
      $("calendar").innerHTML = h;
    } catch (e) { failBox("calendar", e); }
  }

  async function loadCapsule() {
    try {
      var params = Object.assign({ year: state.year, month: state.month }, scopeParam());
      var x = (await api("capsule", params)) || {};
      var box = $("capsule");
      box.hidden = false;
      box.innerHTML = "<h3>◈ " + esc(x.year) + " 年 " + esc(x.month) + " 月 · 生活年轮卡</h3>" +
        "<p>活跃 " + esc(x.active_days || 0) + " 天 · 早晚安 " + esc(x.sessions || 0) +
        " 次 · 随手记 " + esc(x.notes || 0) + " 条 · 总记录值 " + esc(x.score || 0) + "</p>";
    } catch (e) { toast((e && e.message) || "年轮卡生成失败", "bad"); }
  }

  // 联想（只读）
  async function loadLinker() {
    try {
      var x = (await api("linker")) || {};
      if (!x.enabled) {
        $("linker").innerHTML = '<div class="hint">联想探测未开启（配置项 linker_enabled）。开启后仅显示是否安装，绝不读写记忆。</div>';
        return;
      }
      $("linker").innerHTML = (x.items || []).map(function (it) {
        return '<div class="kpi"><div class="k-label">' + esc(it.label) +
          '</div><div class="k-val" style="font-size:18px">' +
          (it.installed ? "已安装" : "未安装") + "</div></div>";
      }).join("");
    } catch (e) { failBox("linker", e); }
  }

  // 推荐
  async function loadRecs() {
    try {
      var x = (await api("recommend")) || {};
      var rows = x.items || [];
      $("recs").innerHTML = rows.map(function (r) {
        return '<div class="rec"><b>' + esc(r.name) + '</b> <span class="tag">' +
          esc(r.category || "") + '</span><p>' + esc(r.why) + "</p></div>";
      }).join("");
    } catch (e) { failBox("recs", e); }
  }

  function refresh() {
    loadOverview(); loadNotes(); loadSessions(); loadStats();
    loadCalendar(); loadLinker(); loadRecs();
  }

  async function doAction(fn) {
    try { await fn(); } catch (err) {
      var msg = (err && err.message) || "操作失败";
      if (err && err.code === 401) msg = "口令错误（配置项 panel_token）——在右上角填入口令后再试";
      toast(msg, "bad");
    }
  }

  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-act],[data-del-note],[data-fix-session],[data-del-session]");
    if (!b) return;
    var act = b.getAttribute("data-act");
    if (act === "refresh") refresh();
    else if (act === "prevMonth") {
      state.month--; if (state.month < 1) { state.month = 12; state.year--; }
      $("capsule").hidden = true; loadCalendar();
    } else if (act === "nextMonth") {
      state.month++; if (state.month > 12) { state.month = 1; state.year++; }
      $("capsule").hidden = true; loadCalendar();
    } else if (act === "capsule") loadCapsule();
    else if (act === "addNote") {
      doAction(async function () {
        var content = $("noteText").value.trim();
        if (!content) throw new Error("随手记内容不能为空");
        await api("note/add", undefined, {
          scope: $("noteScope").value.trim(), user_id: $("noteUser").value.trim(),
          content: content, mood: $("noteMood").value.trim()
        });
        $("noteText").value = ""; $("noteMood").value = "";
        toast("记下了");
        loadNotes(); loadOverview(); loadCalendar();
      });
    } else if (b.hasAttribute("data-del-note")) {
      var nid = b.getAttribute("data-del-note");
      if (!window.confirm("删除这条随手记？")) return;
      doAction(async function () {
        await api("note/delete", undefined, { id: nid });
        toast("已删除记录 #" + nid);
        loadNotes(); loadOverview(); loadCalendar();
      });
    } else if (b.hasAttribute("data-fix-session")) {
      var sid = b.getAttribute("data-fix-session");
      var old = b.getAttribute("data-sleep") || "";
      var input = window.prompt("会话 #" + sid + " 的睡眠小时（0-48）：", old);
      if (input === null) return;
      doAction(async function () {
        await api("session/update", undefined, { id: sid, sleep_hours: input.trim() });
        toast("已修正会话 #" + sid);
        loadSessions(); loadStats(); loadOverview(); loadCalendar();
      });
    } else if (b.hasAttribute("data-del-session")) {
      var did = b.getAttribute("data-del-session");
      if (!window.confirm("删除会话 #" + did + "？")) return;
      doAction(async function () {
        await api("session/delete", undefined, { id: did });
        toast("已删除会话 #" + did);
        loadSessions(); loadStats(); loadOverview(); loadCalendar();
      });
    }
  });

  function bindInputs() {
    var sf = $("scopeFilter"), tk = $("panelToken");
    state.scope = String(storeGet("scope", "") || "");
    sf.value = state.scope;
    tk.value = token();
    sf.addEventListener("change", function () {
      state.scope = sf.value.trim();
      storeSet("scope", state.scope);
      refresh();
    });
    tk.addEventListener("change", function () {
      storeSet("token", tk.value.trim());
      toast("口令已保存到本机浏览器");
    });
  }

  async function boot() {
    bindInputs();
    if (bridge && typeof bridge.ready === "function") {
      try { await Promise.race([bridge.ready(), sleep(2000)]); } catch (e) {}
    }
    if (!bridge) {
      toast("未检测到宿主 bridge，改用直连接口（请从 AstrBot 插件页面打开）");
    }
    refresh();
  }
  boot();
})();
