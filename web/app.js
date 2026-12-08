/* Task Manager – OSM Public -> VMAP */
(() => {
  "use strict";
  const CFG = window.TM_CONFIG || {};
  const DEMO = !CFG.SUPABASE_URL || new URLSearchParams(location.search).has("demo");
  const TZ = "Asia/Ho_Chi_Minh";
  const $ = (s) => document.querySelector(s);

  // ------------------------------------------------------------------ utils
  const dtFmt = new Intl.DateTimeFormat("vi-VN", { timeZone: TZ, day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit", hour12: false });
  const fmtDT = (v) => (v ? dtFmt.format(new Date(v)) : "");
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const nameOf = (email) => (email || "").split("@")[0];
  const groupsOf = (r) => (r.change_group || "").split("; ").filter(Boolean);
  let toastTimer;
  function toast(msg, err = false) {
    const t = $("#toast");
    t.textContent = msg;
    t.className = "toast" + (err ? " err" : "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.add("hidden"), err ? 5000 : 2500);
  }
  const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };

  // ------------------------------------------------------------------ backends
  function supabaseBackend() {
    const sb = window.supabase.createClient(CFG.SUPABASE_URL, CFG.SUPABASE_ANON_KEY, { auth: { persistSession: true, autoRefreshToken: true } });
    let user = null;
    const unwrap = ({ data, error }) => { if (error) throw new Error(error.message); return data; };
    return {
      async session() { const { data } = await sb.auth.getSession(); user = data.session?.user || null; return user; },
      async signIn(email, password) { const d = unwrap(await sb.auth.signInWithPassword({ email, password })); user = d.user; return user; },
      async signUp(email, password) {
        const d = unwrap(await sb.auth.signUp({ email, password }));
        if (!d.session) throw new Error("Tài khoản đã tạo nhưng Supabase đang bật xác nhận email (Confirm email). Nhờ quản trị tắt mục này.");
        user = d.user; return user;
      },
      async signOut() { await sb.auth.signOut(); },
      async tasks() {
        const all = [];
        for (let from = 0; ; from += 1000) {
          const rows = unwrap(await sb.from("tasks").select("*").order("id", { ascending: false }).range(from, from + 999));
          all.push(...rows);
          if (rows.length < 1000) break;
        }
        return all;
      },
      async runs() { return unwrap(await sb.from("runs").select("*").order("id", { ascending: false }).limit(20)); },
      async rpc(fn, args) { return unwrap(await sb.rpc(fn, args)); },
      async loadPrefs() { const d = unwrap(await sb.from("user_prefs").select("prefs").eq("user_id", user.id).maybeSingle()); return d?.prefs || {}; },
      async savePrefs(prefs) { unwrap(await sb.from("user_prefs").upsert({ user_id: user.id, prefs, updated_at: new Date().toISOString() })); },
      subscribe(onTask, onRun) {
        sb.channel("tm")
          .on("postgres_changes", { event: "*", schema: "public", table: "tasks" }, (p) => onTask(p.eventType, p.new, p.old))
          .on("postgres_changes", { event: "*", schema: "public", table: "runs" }, () => onRun())
          .subscribe();
      },
    };
  }

  // Chế độ DEMO: dữ liệu mẫu + luật giống hệt hàm RPC trên Supabase, lưu trong trình duyệt.
  function demoBackend() {
    let email = localStorage.getItem("tm_demo_email");
    let db = null;
    const load = async () => {
      if (db) return db;
      const saved = localStorage.getItem("tm_demo_db");
      if (saved) { db = JSON.parse(saved); return db; }
      const r = await fetch("demo-data.json");
      const j = await r.json();
      db = { tasks: j.rows.map((row, i) => ({ id: i + 1, claim: false, qc_check: false, ...row })), runs: j.runs || [] };
      return db;
    };
    const persist = () => localStorage.setItem("tm_demo_db", JSON.stringify(db));
    const now = () => new Date().toISOString();
    const fail = (m) => { throw new Error(m); };
    const rules = {
      claim_task({ p_id, p_claim }, t) {
        if (p_claim) { if (t.claim) fail("Task này đã được người khác Claim"); Object.assign(t, { claim: true, mapops_name: nameOf(email), mapops_email: email, mapops_start: now(), mapops_end: null }); }
        else { if (!t.claim || t.mapops_email !== email || t.qc_check) fail("Chỉ người đã Claim mới bỏ Claim được (và task chưa được QC)"); Object.assign(t, { claim: false, mapops_name: null, mapops_email: null, mapops_start: null, mapops_end: null, action: null }); }
      },
      set_action({ p_action }, t) {
        if (!t.claim || t.mapops_email !== email || t.qc_check) fail("Chỉ người đã Claim mới chọn Action được (và task chưa được QC)");
        t.action = p_action || null; t.mapops_end = p_action ? now() : null;
      },
      update_mapops_field({ p_field, p_value }, t) { if (!t.claim || t.mapops_email !== email) fail("Chỉ người đã Claim mới sửa được cột Map Ops"); t[p_field] = p_value || null; },
      qc_check_task({ p_check }, t) {
        if (p_check) { if (t.qc_check || !t.claim || !t.action) fail("Không QC được: task chưa có Action hoặc đã có người QC"); Object.assign(t, { qc_check: true, qc_name: nameOf(email), qc_email: email, qc_start: now(), qc_end: null }); }
        else { if (!t.qc_check || t.qc_email !== email) fail("Chỉ người đã QC_check mới bỏ tick được"); Object.assign(t, { qc_check: false, qc_name: null, qc_email: null, qc_start: null, qc_end: null, qc_status: null }); }
      },
      set_qc_status({ p_status }, t) { if (!t.qc_check || t.qc_email !== email) fail("Chỉ người đã QC_check mới chọn QC Status được"); t.qc_status = p_status || null; t.qc_end = p_status ? now() : null; },
      update_qc_field({ p_field, p_value }, t) { if (!t.qc_check || t.qc_email !== email) fail("Chỉ người đã QC_check mới sửa được cột QC"); t[p_field] = p_value || null; },
    };
    return {
      async session() { return email ? { email } : null; },
      async signIn(e) { email = e.toLowerCase(); localStorage.setItem("tm_demo_email", email); return { email }; },
      async signUp(e) { return this.signIn(e); },
      async signOut() { localStorage.removeItem("tm_demo_email"); email = null; },
      async tasks() { return structuredClone((await load()).tasks); },
      async runs() { return (await load()).runs; },
      async rpc(fn, args) {
        await load();
        const t = db.tasks.find((x) => x.id === args.p_id);
        if (!t) fail("Không tìm thấy task");
        rules[fn](args, t); t.updated_at = now(); persist();
        return structuredClone(t);
      },
      async loadPrefs() { return JSON.parse(localStorage.getItem("tm_prefs_" + email) || "{}"); },
      async savePrefs(p) { localStorage.setItem("tm_prefs_" + email, JSON.stringify(p)); },
      subscribe() {},
    };
  }

  const api = DEMO ? demoBackend() : supabaseBackend();
  let me = null;           // email người dùng hiện tại
  let table = null;
  let allRows = [];
  let runs = [];
  let prefs = {};
  let statsScope = "all";
  let restoring = false;

  // ------------------------------------------------------------------ login
  async function boot() {
    if (DEMO) $("#demo-badge").classList.remove("hidden");
    const u = await api.session();
    if (u) return startApp(u.email);
    $("#login").classList.remove("hidden");
    if (DEMO) $("#login-msg").textContent = "Chế độ DEMO: nhập email và mật khẩu bất kỳ.";
  }
  let signUpMode = false;
  function setLoginMode(signUp) {
    signUpMode = signUp;
    $("#login-title").textContent = signUp ? "Tạo tài khoản" : "Đăng nhập";
    $("#login-submit").textContent = signUp ? "Tạo tài khoản và vào" : "Đăng nhập";
    $("#login-toggle").textContent = signUp ? "Đã có tài khoản? Đăng nhập" : "Chưa có tài khoản? Tạo tài khoản";
    $("#password2-wrap").classList.toggle("hidden", !signUp);
    $("#password2").required = signUp;
    $("#password").autocomplete = signUp ? "new-password" : "current-password";
    $("#login-msg").className = "msg"; $("#login-msg").textContent = "";
  }
  $("#login-toggle").addEventListener("click", () => setLoginMode(!signUpMode));
  const authMessage = (m) => {
    if (/invalid login credentials/i.test(m)) return "Sai email hoặc mật khẩu. Nếu chưa có tài khoản, bấm \"Tạo tài khoản\".";
    if (/already registered|already exists/i.test(m)) return "Email này đã có tài khoản. Hãy đăng nhập.";
    if (/at least \d+ characters|password should/i.test(m)) return "Mật khẩu cần ít nhất 6 ký tự.";
    if (/email not confirmed/i.test(m)) return "Tài khoản chưa được xác nhận email. Nhờ quản trị tắt Confirm email hoặc xóa tài khoản để tạo lại.";
    if (/rate limit|too many/i.test(m)) return "Thử quá nhiều lần, vui lòng đợi vài phút.";
    return m;
  };
  $("#login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const email = $("#email").value.trim().toLowerCase();
    const password = $("#password").value;
    const msg = $("#login-msg");
    if (signUpMode && password !== $("#password2").value) { msg.className = "msg err"; msg.textContent = "Hai mật khẩu không khớp."; return; }
    msg.className = "msg"; msg.textContent = signUpMode ? "Đang tạo tài khoản..." : "Đang đăng nhập...";
    try {
      const u = signUpMode ? await api.signUp(email, password) : await api.signIn(email, password);
      $("#login").classList.add("hidden");
      startApp(u.email);
    } catch (err) { msg.className = "msg err"; msg.textContent = authMessage(err.message); }
  });
  $("#logout").addEventListener("click", async () => { await api.signOut(); location.reload(); });

  // ------------------------------------------------------------------ table columns
  const canMapOps = (d) => d.claim && d.mapops_email === me && !d.qc_check;
  const canMapOpsText = (d) => d.claim && d.mapops_email === me;
  const canQc = (d) => d.qc_check && d.qc_email === me;

  const inFilter = (headerValue, rowValue) => !headerValue || !headerValue.length || headerValue.includes(rowValue ?? "");
  const emptyCheck = (v) => v === null || v === undefined || v === "" || (Array.isArray(v) && !v.length) || (typeof v === "object" && !Array.isArray(v) && !v.from && !v.to);

  function listFilter(values) {
    return {
      headerFilter: "list",
      headerFilterParams: values ? { values, multiselect: true, clearable: true } : { valuesLookup: "all", sort: "asc", multiselect: true, clearable: true, autocomplete: false },
      headerFilterFunc: inFilter,
      headerFilterEmptyCheck: emptyCheck,
    };
  }
  const textFilter = { headerFilter: "input", headerFilterPlaceholder: "lọc...", headerFilterFunc: "like" };

  function dateRangeEditor(cell, onRendered, success) {
    const v = cell.getValue() || {};
    const box = document.createElement("div");
    box.className = "daterange";
    const a = document.createElement("input"); a.type = "date"; a.value = v.from || ""; a.title = "Từ ngày";
    const b = document.createElement("input"); b.type = "date"; b.value = v.to || ""; b.title = "Đến ngày";
    const fire = () => success({ from: a.value, to: b.value });
    a.addEventListener("change", fire); b.addEventListener("change", fire);
    box.append(a, b);
    return box;
  }
  const vnDay = (iso) => (iso ? new Date(iso).toLocaleDateString("sv-SE", { timeZone: TZ }) : "");
  const dateFilter = {
    headerFilter: dateRangeEditor,
    headerFilterFunc: (hv, rv) => { const d = vnDay(rv); if (!d) return false; return (!hv.from || d >= hv.from) && (!hv.to || d <= hv.to); },
    headerFilterEmptyCheck: emptyCheck,
    headerFilterLiveFilter: false,
  };
  const boolFilter = {
    headerFilter: "list",
    headerFilterParams: { values: { yes: "Đã tick", no: "Chưa tick" }, clearable: true },
    headerFilterFunc: (hv, rv) => (hv === "yes" ? !!rv : !rv),
  };

  const linkFmt = (label) => (cell) => { const v = cell.getValue(); return v ? `<a href="${esc(v)}" target="_blank" rel="noopener">${label}</a>` : ""; };
  const dtCol = (field, title, extra = {}) => ({ title, field, width: 125, formatter: (c) => fmtDT(c.getValue()), sorter: (a, b) => new Date(a || 0) - new Date(b || 0), ...dateFilter, ...extra });
  const editCls = (pred) => (cell) => { const el = cell.getElement(); el.classList.toggle("can-edit", pred(cell.getData())); };
  const textEditCol = (field, title, pred, rpcName) => ({
    title, field, width: 140, ...textFilter, editor: "input", editable: (cell) => pred(cell.getData()),
    formatter: (cell) => { editCls(pred)(cell); return esc(cell.getValue()); },
    cellEdited: (cell) => callRpc(rpcName, { p_id: cell.getData().id, p_field: field, p_value: cell.getValue() || "" }, cell),
  });
  const tickCol = (field, title, onClick, lockedFn) => ({
    title, field, width: 74, hozAlign: "center", ...boolFilter,
    formatter: (cell) => {
      const d = cell.getData();
      const on = !!cell.getValue();
      const locked = lockedFn(d);
      return `<span class="tick ${on ? "on" : "off"} ${locked ? "locked" : ""}" title="${locked ? "Không thể thay đổi" : "Bấm để tick / bỏ tick"}">${on ? "☑" : "☐"}</span>`;
    },
    cellClick: (e, cell) => onClick(cell),
  });

  function columns() {
    const TICKET = [
      { title: "ID đối tượng", field: "osm_id", frozen: true, width: 120, ...textFilter, headerFilterFunc: (hv, rv) => String(rv).includes(String(hv).trim()),
        formatter: (c) => { const d = c.getData(); return `<a href="https://www.openstreetmap.org/${d.osm_type}/${d.osm_id}" target="_blank" rel="noopener">${d.osm_id}</a>`; } },
      { title: "Tên", field: "name", width: 160, ...textFilter },
      { title: "Khu vực", field: "province", width: 140, ...listFilter() },
      { title: "H3", field: "h3", width: 130, ...textFilter },
      { title: "Changeset", field: "changeset", width: 105, ...textFilter, headerFilterFunc: (hv, rv) => String(rv).includes(String(hv).trim()),
        formatter: (c) => { const d = c.getData(); return `<a href="https://www.openstreetmap.org/changeset/${d.changeset}" target="_blank" rel="noopener">${d.changeset}</a>`; },
        tooltip: (e, c) => { const d = c.getData(); return [d.cs_comment && "Comment: " + d.cs_comment, d.cs_source && "Source: " + d.cs_source].filter(Boolean).join("\n") || ""; } },
      dtCol("edited_at", "Thời gian (GMT+7)"),
      { title: "Người dùng", field: "osm_user", width: 120, ...listFilter() },
      { title: "Loại", field: "osm_type", width: 85, ...listFilter(["node", "way", "relation"]) },
      { title: "Version", field: "version", width: 75, hozAlign: "right", ...textFilter, headerFilterFunc: (hv, rv) => String(rv) === String(hv).trim() },
      { title: "History", field: "history", width: 260, ...textFilter, formatter: (c) => `<div class="cell-pre">${esc(c.getValue())}</div>`, tooltip: true },
      { title: "Hành động", field: "cs_action", width: 130, ...listFilter() },
      { title: "Kiểu thay đổi", field: "change_type", width: 100, ...listFilter(["Modify", "Delete", "Create"]) },
      { title: "Nhóm", field: "change_group", width: 160, headerFilter: "list",
        headerFilterParams: { valuesLookup: () => [...new Set(allRows.flatMap(groupsOf))].sort(), multiselect: true, clearable: true },
        headerFilterFunc: (hv, rv) => { const g = groupsOf({ change_group: rv }); return hv.some((x) => g.includes(x)); }, headerFilterEmptyCheck: emptyCheck },
      { title: "Chi tiết thẻ thay đổi", field: "tag_changes", width: 220, ...textFilter, tooltip: true },
      { title: "Ban đầu", field: "before_value", width: 160, ...textFilter, tooltip: true },
      { title: "Sau chỉnh sửa", field: "after_value", width: 160, ...textFilter, tooltip: true },
      { title: "Đề xuất chỉnh sửa từ OSM public vào VOSM", field: "suggestion", width: 230, ...textFilter, tooltip: true },
      { title: "Link OSM public", field: "link_osm_public", width: 90, formatter: linkFmt("OSMCha"), ...textFilter },
      { title: "Link VOSM", field: "link_vosm", width: 80, formatter: linkFmt("VOSM"), ...textFilter },
    ];
    const MAPOPS = [
      tickCol("claim", "Claim", onClaim, (d) => d.claim && (d.mapops_email !== me || d.qc_check)),
      { title: "mapops_name", field: "mapops_name", width: 110, ...listFilter() },
      dtCol("mapops_start", "Ngày thực hiện"),
      dtCol("mapops_end", "Ngày kết thúc"),
      { title: "Action", field: "action", width: 110, ...listFilter(["Modify", "Delete", "Create", "Do Nothing"]),
        editor: "list", editorParams: { values: ["", "Modify", "Delete", "Create", "Do Nothing"] }, editable: (c) => canMapOps(c.getData()),
        formatter: (c) => { editCls(canMapOps)(c); return esc(c.getValue()); },
        cellEdited: (c) => callRpc("set_action", { p_id: c.getData().id, p_action: c.getValue() || "" }, c) },
      textEditCol("mo_note", "Note", canMapOpsText, "update_mapops_field"),
      textEditCol("mo_changeset", "Changeset", canMapOpsText, "update_mapops_field"),
      textEditCol("mo_source", "Source", canMapOpsText, "update_mapops_field"),
    ];
    const QC = [
      tickCol("qc_check", "QC_check", onQcCheck, (d) => (d.qc_check ? d.qc_email !== me : !(d.claim && d.action))),
      { title: "QC_name", field: "qc_name", width: 100, ...listFilter() },
      dtCol("qc_start", "Ngày thực hiện QC"),
      dtCol("qc_end", "Ngày kết thúc QC"),
      { title: "QC Status", field: "qc_status", width: 100, ...listFilter(["Accept", "Reject", "Recheck", "Pending"]),
        editor: "list", editorParams: { values: ["", "Accept", "Reject", "Recheck", "Pending"] }, editable: (c) => canQc(c.getData()),
        formatter: (c) => { editCls(canQc)(c); const v = c.getValue(); return v ? `<span class="pill ${esc(v)}">${esc(v)}</span>` : ""; },
        cellEdited: (c) => callRpc("set_qc_status", { p_id: c.getData().id, p_status: c.getValue() || "" }, c) },
      textEditCol("qc_note", "QC Note", canQc, "update_qc_field"),
      textEditCol("qc_source", "Source", canQc, "update_qc_field"),
    ];
    // Mỗi cột có id duy nhất (field) để lưu bộ lọc; 2 cột "Changeset"/"Source" khác field nên không trùng.
    return [
      { title: "Ticket", cssClass: "grp-ticket", columns: TICKET.map((c) => ({ ...c, cssClass: "grp-ticket" })) },
      { title: "Map Ops", cssClass: "grp-mapops", columns: MAPOPS.map((c) => ({ ...c, cssClass: "grp-mapops" })) },
      { title: "QC", cssClass: "grp-qc", columns: QC.map((c) => ({ ...c, cssClass: "grp-qc" })) },
    ];
  }

  // ------------------------------------------------------------------ actions
  async function callRpc(fn, args, cell) {
    try {
      const row = await api.rpc(fn, args);
      upsertRow(row);
      return row;
    } catch (err) {
      toast(err.message, true);
      if (cell) cell.restoreOldValue();
      return null;
    }
  }
  async function onClaim(cell) {
    const d = cell.getData();
    if (!d.claim) return callRpc("claim_task", { p_id: d.id, p_claim: true });
    if (d.mapops_email !== me) return toast(`Task đã được ${d.mapops_name} Claim`, true);
    if (d.qc_check) return toast("Task đã được QC, không bỏ Claim được", true);
    if (confirm("Bỏ Claim task này? Action và ngày thực hiện sẽ bị xóa.")) callRpc("claim_task", { p_id: d.id, p_claim: false });
  }
  async function onQcCheck(cell) {
    const d = cell.getData();
    if (!d.qc_check) {
      if (!d.claim || !d.action) return toast("Task cần được Map Ops Claim và chọn Action trước khi QC", true);
      return callRpc("qc_check_task", { p_id: d.id, p_check: true });
    }
    if (d.qc_email !== me) return toast(`Task đang được ${d.qc_name} QC`, true);
    if (confirm("Bỏ QC_check? QC Status và ngày QC sẽ bị xóa.")) callRpc("qc_check_task", { p_id: d.id, p_check: false });
  }
  function upsertRow(row) {
    if (!row || !row.id) return;
    const i = allRows.findIndex((r) => r.id === row.id);
    if (i >= 0) allRows[i] = row; else allRows.unshift(row);
    table.updateOrAddData([row]).then(() => { const r = table.getRow(row.id); if (r) r.reformat(); });
    renderStats();
  }

  // ------------------------------------------------------------------ prefs (bộ lọc riêng từng người)
  const savePrefs = debounce(async () => {
    if (restoring || !table) return;
    prefs = {
      filters: table.getHeaderFilters().map((f) => ({ field: f.field, value: f.value })),
      sorters: table.getSorters().map((s) => ({ column: s.field, dir: s.dir })),
      hidden: table.getColumns().filter((c) => !c.isVisible()).map((c) => c.getField()),
      statsScope,
      statsCollapsed: $("#stats-body").classList.contains("hidden"),
      guideOpen: !$("#guide-body").classList.contains("hidden"),
    };
    try { await api.savePrefs(prefs); } catch (err) { console.warn("Không lưu được bộ lọc", err); }
  }, 800);

  function applyPrefs() {
    restoring = true;
    try {
      (prefs.hidden || []).forEach((f) => { const c = table.getColumn(f); if (c) c.hide(); });
      (prefs.filters || []).forEach((f) => { if (table.getColumn(f.field)) table.setHeaderFilterValue(f.field, f.value); });
      if (prefs.sorters?.length) table.setSort(prefs.sorters.filter((s) => table.getColumn(s.column)));
      if (prefs.statsScope) setScope(prefs.statsScope, false);
      if (prefs.statsCollapsed) toggleStats(false);
    } finally {
      setTimeout(() => { restoring = false; }, 300);
    }
  }

  // ------------------------------------------------------------------ stats
  function setScope(scope, save = true) {
    statsScope = scope;
    document.querySelectorAll(".seg button").forEach((b) => b.classList.toggle("on", b.dataset.scope === scope));
    renderStats();
    if (save) savePrefs();
  }
  document.querySelectorAll(".seg button").forEach((b) => b.addEventListener("click", () => setScope(b.dataset.scope)));
  function toggleStats(save = true) {
    const body = $("#stats-body");
    body.classList.toggle("hidden");
    $("#toggle-stats").textContent = body.classList.contains("hidden") ? "Mở rộng" : "Thu gọn";
    if (save) savePrefs();
  }
  $("#toggle-stats").addEventListener("click", () => toggleStats());

  // Hướng dẫn: mở sẵn lần đầu; sau đó nhớ trạng thái ẩn/hiện theo từng tài khoản.
  function setGuide(open, save = true) {
    $("#guide-body").classList.toggle("hidden", !open);
    $("#toggle-guide").textContent = open ? "Ẩn hướng dẫn" : "Xem hướng dẫn";
    $("#toggle-guide").setAttribute("aria-expanded", String(open));
    if (save) savePrefs();
  }
  $("#toggle-guide").addEventListener("click", () => setGuide($("#guide-body").classList.contains("hidden")));

  function countBy(rows, fn) {
    const m = new Map();
    rows.forEach((r) => [].concat(fn(r)).forEach((k) => { k = k || "(trống)"; m.set(k, (m.get(k) || 0) + 1); }));
    return [...m.entries()].sort((a, b) => b[1] - a[1]);
  }
  function nextRun() {
    const anchor = new Date(CFG.ANCHOR_DATE + "T00:00:00+07:00");
    const every = (CFG.EVERY_DAYS || 2) * 86400000;
    const now = Date.now();
    const k = Math.floor((now - anchor) / every) + 1;
    return new Date(anchor.getTime() + Math.max(k, 0) * every);
  }
  function breakdown(title, entries, field, max = 8) {
    const top = entries.slice(0, max);
    const peak = top[0]?.[1] || 1;
    const rows = top.map(([k, n]) => `<div class="bd-row" data-field="${field || ""}" data-value="${esc(k)}" title="${field ? "Bấm để lọc theo giá trị này" : ""}">
      <div class="bd-label"><i style="width:${(n / peak) * 100}%"></i><span>${esc(k)}</span></div><div class="bd-n">${n}</div></div>`).join("");
    return `<div class="bd"><h3>${esc(title)}</h3>${rows || '<div class="muted">—</div>'}</div>`;
  }
  function renderStats() {
    if (!table) return;
    const rows = statsScope === "filtered" ? table.getData("active") : allRows;
    const latestRun = runs.find((r) => r.status === "success");
    const latestRows = latestRun ? rows.filter((r) => r.run_id === latestRun.id) : [];
    const claimed = rows.filter((r) => r.claim);
    const done = rows.filter((r) => r.action);
    const qc = (s) => rows.filter((r) => r.qc_status === s).length;
    const kpi = (v, l, cls = "") => `<div class="kpi ${cls}"><div class="v">${v}</div><div class="l">${l}</div></div>`;
    $("#kpis").innerHTML = [
      kpi(rows.length, "Tổng task"),
      kpi(latestRows.length, "Task kỳ mới nhất"),
      kpi(rows.length - claimed.length, "Chưa claim", "warn"),
      kpi(claimed.length - done.length, "Đang làm"),
      kpi(done.length, "Map Ops xong", "ok"),
      kpi(rows.filter((r) => r.action && !r.qc_check).length, "Chờ QC", "warn"),
      kpi(qc("Accept"), "QC Accept", "ok"),
      kpi(qc("Reject"), "QC Reject", "bad"),
      kpi(qc("Recheck"), "QC Recheck", "warn"),
      kpi(qc("Pending"), "QC Pending"),
    ].join("");
    const runRows = runs.slice(0, 6).map((r) => `<tr><td>${fmtDT(r.window_start)} → ${fmtDT(r.window_end)}</td>
      <td class="st-${r.status}">${r.status === "success" ? "Thành công" : r.status === "failed" ? "Lỗi" : "Đang chạy"}</td>
      <td>${r.stats?.in_aoi ?? "—"} đối tượng</td></tr>`).join("");
    $("#breakdowns").innerHTML = [
      breakdown("Kiểu thay đổi", countBy(rows, (r) => r.change_type), "change_type"),
      breakdown("Nhóm", countBy(rows, groupsOf), "change_group"),
      breakdown("Khu vực", countBy(rows, (r) => r.province), "province"),
      breakdown("Loại", countBy(rows, (r) => r.osm_type), "osm_type"),
      breakdown("Map Ops theo người", countBy(claimed, (r) => r.mapops_name), "mapops_name"),
      breakdown("QC theo người", countBy(rows.filter((r) => r.qc_check), (r) => r.qc_name), "qc_name"),
      `<div class="bd"><h3>Lần chạy tự động · kế tiếp ${fmtDT(nextRun())}</h3><table class="runs">${runRows || '<tr><td class="muted">Chưa có lần chạy</td></tr>'}</table></div>`,
    ].join("");
    $("#breakdowns").querySelectorAll(".bd-row[data-field]").forEach((el) => el.addEventListener("click", () => {
      const f = el.dataset.field; if (!f) return;
      table.setHeaderFilterValue(f, [el.dataset.value === "(trống)" ? "" : el.dataset.value]);
    }));
    const last = runs.find((r) => r.status === "success");
    $("#sync-info").textContent = last ? `Đã đồng bộ đến ${fmtDT(last.window_end)} · lần kế tiếp ${fmtDT(nextRun())}` : `Lần chạy kế tiếp ${fmtDT(nextRun())}`;
  }

  // ------------------------------------------------------------------ toolbar
  function updateCount() {
    const n = table.getDataCount("active");
    $("#row-count").textContent = n;
    const f = table.getHeaderFilters().length;
    $("#filter-note").textContent = f ? `· đang lọc ${f} cột (chỉ mình bạn thấy)` : "";
  }
  $("#clear-filters").addEventListener("click", () => { table.clearHeaderFilter(); table.clearSort(); });
  $("#mine").addEventListener("click", () => {
    table.setHeaderFilterValue("mapops_name", [nameOf(me)]);
  });
  $("#export").addEventListener("click", () => table.download("xlsx", `task_manager_${new Date().toISOString().slice(0, 10)}.xlsx`, { sheetName: "Tasks" }));
  $("#columns-btn").addEventListener("click", () => {
    const menu = $("#columns-menu");
    if (!menu.classList.contains("hidden")) return menu.classList.add("hidden");
    menu.innerHTML = "";
    table.getColumns().forEach((col) => {
      const def = col.getDefinition();
      const label = document.createElement("label");
      const cb = document.createElement("input");
      cb.type = "checkbox"; cb.checked = col.isVisible();
      cb.addEventListener("change", () => { cb.checked ? col.show() : col.hide(); savePrefs(); });
      label.append(cb, " " + def.title + (["mo_changeset", "mo_source"].includes(def.field) ? " (Map Ops)" : def.field === "qc_source" ? " (QC)" : ""));
      menu.append(label);
    });
    menu.classList.remove("hidden");
  });

  // ------------------------------------------------------------------ start
  async function startApp(email) {
    me = (email || "").toLowerCase();
    $("#app").classList.remove("hidden");
    $("#user-name").textContent = nameOf(me);
    [allRows, runs, prefs] = await Promise.all([api.tasks(), api.runs(), api.loadPrefs().catch(() => ({}))]);
    setGuide(prefs.guideOpen !== false, false);
    table = new Tabulator("#table", {
      data: allRows,
      index: "id",
      height: "calc(100vh - 140px)",
      layout: "fitData",
      columns: columns(),
      columnHeaderVertAlign: "bottom",
      placeholder: "Chưa có task",
      pagination: false,
      renderVertical: "virtual",
      headerFilterLiveFilterDelay: 400,
      initialSort: [{ column: "edited_at", dir: "desc" }],
    });
    table.on("tableBuilt", () => { applyPrefs(); updateCount(); renderStats(); });
    table.on("dataProcessed", () => { updateCount(); renderStats(); });
    table.on("dataFiltered", () => { setTimeout(() => { updateCount(); if (statsScope === "filtered") renderStats(); savePrefs(); }, 0); });
    table.on("dataSorted", () => savePrefs());
    table.on("columnVisibilityChanged", () => savePrefs());
    api.subscribe((type, row, old) => {
      if (type === "DELETE") { allRows = allRows.filter((r) => r.id !== old.id); table.deleteRow(old.id).catch(() => {}); renderStats(); }
      else upsertRow(row);
    }, async () => { runs = await api.runs(); renderStats(); });
  }

  boot().catch((err) => { console.error(err); toast("Lỗi khởi động: " + err.message, true); });
})();
