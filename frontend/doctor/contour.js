// قسم «جلسات تكسير الدهون وشد ونحت الجسم» داخل ملف المريض.
// السكرتيرة: تُدخل الجلسات والقياسات والخطة فقط. الطبيبة: ترى النتائج وتعدّل وتحذف وتطبع التقرير.
// يعتمد على المتغيرات العامة في patient.html: patientId, role, apiFetch.
(function () {
  "use strict";
  if (typeof role === "undefined" || (role !== "doctor" && role !== "secretary")) return;
  const isDoctor = role === "doctor";

  const root = document.getElementById("ctRoot");
  if (!root) return;
  const API = `/api/patients/${patientId}/contour`;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const DIGITS = { "٠": 0, "١": 1, "٢": 2, "٣": 3, "٤": 4, "٥": 5, "٦": 6, "٧": 7, "٨": 8, "٩": 9, "۰": 0, "۱": 1, "۲": 2, "۳": 3, "۴": 4, "۵": 5, "۶": 6, "۷": 7, "۸": 8, "۹": 9 };
  const num = (v) => {
    const s = String(v ?? "").trim().replace(/[٠-٩۰-۹]/g, (d) => DIGITS[d]).replace(/[٫،,]/g, ".");
    if (!s) return null;
    const n = Number(s);
    return Number.isFinite(n) ? n : NaN;
  };
  const todayISO = () => { const d = new Date(); return new Date(d - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10); };
  const fmtDate = (iso) => { if (!iso) return "—"; const [y, m, d] = iso.slice(0, 10).split("-"); return `${d}-${m}-${y}`; };
  const fmtNum = (n) => (n == null ? "—" : (Math.round(n * 100) / 100).toString());
  const fmtDiff = (n) => (n == null ? "—" : (n > 0 ? "+" : "") + (Math.round(n * 10) / 10).toFixed(1));

  let data = null;          // آخر استجابة من الخادم
  let editingId = null;     // null = جلسة جديدة
  let st = null;            // حالة النموذج الحالي
  let dirty = false;        // تغييرات غير محفوظة (جلسة أو خطة)
  let dirtySession = false, dirtyPlan = false;
  let planSt = null;        // حقول الخطة (تبقى عند إعادة الرسم)
  let loaded = false;

  function setDirty(v, kind) {
    if (kind === "plan") dirtyPlan = v; else if (kind === "session") dirtySession = v; else dirtySession = dirtyPlan = v;
    dirty = dirtySession || dirtyPlan;
    const bar = document.getElementById("ctDirty");
    if (bar) bar.classList.toggle("on", dirty);
  }
  window.addEventListener("beforeunload", (e) => { if (dirty) { e.preventDefault(); e.returnValue = ""; } });

  function blankState() {
    const dev = data.meta.devices.find((d) => d.is_active);
    return {
      session_date: todayISO(), session_time: "", status: "completed",
      device_id: dev ? dev.id : "", procedure_type: "fat_breaking", areas: [],
      duration_minutes: "", energy_value: "", energy_unit: dev ? dev.default_energy_unit : "",
      device_settings: {}, notes: "", doctor_notes: "", patient_response: "", side_effects: "",
      before: {}, after: {},
    };
  }
  function stateFrom(s) {
    const ds = {};
    (s.device_settings || []).forEach((x) => { ds[x.field_id] = x.value; });
    return {
      session_date: s.session_date, session_time: s.session_time || "", status: s.status,
      device_id: s.device_id || "", procedure_type: s.procedure_type, areas: [...s.areas],
      duration_minutes: s.duration_minutes ?? "", energy_value: s.energy_value ?? "", energy_unit: s.energy_unit || "",
      device_settings: ds, notes: s.notes, doctor_notes: s.doctor_notes,
      patient_response: s.patient_response, side_effects: s.side_effects,
      before: { ...s.measures_before }, after: { ...s.measures_after },
    };
  }

  function allowedKeys(areas) {
    const keys = new Set(["weight"]);
    data.meta.areas.forEach((a) => { if (areas.includes(a.value)) a.measures.forEach((k) => keys.add(k)); });
    return Object.keys(data.meta.measure_labels).filter((k) => keys.has(k));
  }
  function currentNumber() {
    if (editingId) return data.sessions.find((s) => s.id === editingId)?.session_number;
    return data.next_session_number;
  }
  // قياسات الجلسة السابقة (بعد الجلسة إن وُجد وإلا قبلها) — للعرض كمرجع فقط
  function previousRef(key) {
    const n = currentNumber();
    const prev = data.sessions.filter((s) => s.session_number < n && (s.measures_after[key] != null || s.measures_before[key] != null)).pop();
    if (!prev) return null;
    return { n: prev.session_number, v: prev.measures_after[key] != null ? prev.measures_after[key] : prev.measures_before[key] };
  }

  function render() {
    const d = data, p = d.plan, l = d.latest;
    const dev = d.meta.devices.find((x) => x.id === Number(st.device_id));
    const fields = dev ? dev.fields : [];
    const devOptions = d.meta.devices.filter((x) => x.is_active || x.id === Number(st.device_id));
    root.innerHTML = `
      <div class="ct-banner"><div style="font-size:1.8rem">🏋️</div><h3>جلسات تكسير الدهون وشد ونحت الجسم<small>Body Contouring &amp; Fat Reduction Sessions</small></h3></div>
      <div class="ct-chips">
        <div class="ct-chip">آخر وزن: <b>${l.weight != null ? esc(fmtNum(l.weight)) + " كغم" : "—"}</b> <small>${l.weight_date ? "(" + fmtDate(l.weight_date) + ")" : ""}</small></div>
        <div class="ct-chip">آخر طول: <b>${l.height_cm != null ? esc(fmtNum(l.height_cm)) + " سم" : "—"}</b> <small>${l.height_date ? "(" + fmtDate(l.height_date) + ")" : ""}</small></div>
        <div class="ct-chip">المقررة: <b>${p.planned_sessions}</b></div>
        <div class="ct-chip">المنجزة: <b>${p.completed_sessions}</b></div>
        <div class="ct-chip">المتبقية: <b>${p.remaining_sessions}</b></div>
        <div class="ct-chip">الجلسة القادمة: <b>${p.next_session_at ? fmtDate(p.next_session_at) : "—"}</b></div>
      </div>
      <div id="ctDirty" class="ct-dirty ${dirty ? "on" : ""}">⚠️ توجد تغييرات غير محفوظة. اضغطي «حفظ» قبل مغادرة الصفحة.</div>
      <div id="ctMsg" class="msg" style="display:none;"></div>

      <div class="ct-cols">
        <div class="card ct-card">
          <h4>تفاصيل الجلسة ${editingId ? "(تعديل جلسة رقم " + currentNumber() + ")" : "(جلسة جديدة)"}</h4>
          <div class="ct-form-grid">
            <div class="field"><label>تاريخ الجلسة *</label><input type="date" id="ct_date" value="${esc(st.session_date)}"></div>
            <div class="field"><label>وقت الجلسة</label><input type="time" id="ct_time" value="${esc(st.session_time)}"></div>
            <div class="field"><label>رقم الجلسة</label><input type="text" id="ct_number" value="${currentNumber()}" disabled></div>
            <div class="field"><label>حالة الجلسة</label><select id="ct_status">${d.meta.statuses.map((s) => `<option value="${s.value}" ${s.value === st.status ? "selected" : ""}>${s.label}</option>`).join("")}</select></div>
            <div class="field"><label>الجهاز المستخدم *</label><select id="ct_device"><option value="">— اختاري —</option>${devOptions.map((x) => `<option value="${x.id}" ${x.id === Number(st.device_id) ? "selected" : ""}>${esc(x.name)}${x.is_active ? "" : " (معطّل)"}</option>`).join("")}</select></div>
            <div class="field"><label>نوع الإجراء *</label><select id="ct_proc">${d.meta.procedures.map((s) => `<option value="${s.value}" ${s.value === st.procedure_type ? "selected" : ""}>${s.label}</option>`).join("")}</select></div>
            <div class="field ct-span2"><label>المنطقة المعالجة (يمكن اختيار أكثر من منطقة)</label>
              <div class="ct-areas" id="ct_areas">${d.meta.areas.map((a) => `<label><input type="checkbox" value="${a.value}" ${st.areas.includes(a.value) ? "checked" : ""}>${a.label}</label>`).join("")}</div></div>
            <div class="field"><label>مدة الجلسة (دقيقة)</label><input type="text" inputmode="numeric" id="ct_duration" value="${esc(st.duration_minutes)}"></div>
            <div class="field"><label>الطاقة المستخدمة</label>
              <div style="display:flex;gap:6px"><input type="text" inputmode="decimal" id="ct_energy" value="${esc(st.energy_value)}" style="flex:1;min-width:0">
              <input type="text" id="ct_unit" list="ct_units" value="${esc(st.energy_unit)}" placeholder="الوحدة" style="width:90px"><datalist id="ct_units">${d.meta.energy_units.map((u) => `<option value="${esc(u)}">`).join("")}</datalist></div></div>
            ${fields.map((f) => `<div class="field"><label>${esc(f.label)}${f.unit ? " (" + esc(f.unit) + ")" : ""}${f.is_required ? " *" : ""}</label>${
              f.field_type === "choice"
                ? `<select data-df="${f.id}"><option value="">—</option>${f.choices.map((c) => `<option ${String(st.device_settings[f.id] ?? "") === c ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>`
                : `<input type="text" ${f.field_type === "number" ? 'inputmode="decimal"' : ""} data-df="${f.id}" value="${esc(st.device_settings[f.id] ?? "")}">`}</div>`).join("")}
            <div class="field ct-span2"><label>ملاحظات الجلسة</label><textarea id="ct_notes">${esc(st.notes)}</textarea></div>
          </div>
        </div>

        <div>
          <div class="card ct-card">
            <h4>القياسات (قبل وبعد الجلسة) — سم</h4>
            <table class="ct-table"><thead><tr><th>القياس</th><th>قبل الجلسة</th><th>بعد الجلسة</th><th>الفرق</th></tr></thead>
              <tbody id="ctMeasRows"></tbody></table>
            <p class="ct-muted" style="margin:8px 0 0">الفرق = بعد − قبل (السالب يعني انخفاضاً). الحقل الفارغ لا يُحسب صفراً. تظهر قياسات المناطق المختارة فقط، والوزن دائماً.</p>
          </div>
          <div class="card ct-card">
            <h4>المتابعة الطبية</h4>
            <div class="field"><label>ملاحظات الطبيبة</label><textarea id="ct_dnotes">${esc(st.doctor_notes)}</textarea></div>
            <div class="field"><label>استجابة المريض</label><textarea id="ct_resp">${esc(st.patient_response)}</textarea></div>
            <div class="field"><label>الأعراض الجانبية</label><textarea id="ct_side">${esc(st.side_effects)}</textarea></div>
          </div>
        </div>
      </div>

      <div class="ct-bar">
        <button type="button" class="btn" id="ctSave">💾 حفظ</button>
        <button type="button" class="btn secondary" id="ctNew">＋ إضافة جلسة جديدة</button>
        ${isDoctor ? '<button type="button" class="btn secondary" id="ctPrint">🖨️ طباعة التقرير</button>' : ""}
      </div>

      <div class="card ct-card" style="margin-top:14px">
        <h4>خطة الجلسات والتقييم الطبي</h4>
        <div class="ct-form-grid">
          <div class="field"><label>عدد الجلسات المقررة</label><input type="text" inputmode="numeric" id="ctp_n" value="${esc(planSt.planned_sessions)}"></div>
          <div class="field"><label>موعد الجلسة القادمة</label><input type="datetime-local" id="ctp_next" value="${esc(planSt.next)}"></div>
          <div class="field ct-span2"><label>تقييم الحالة</label><textarea id="ctp_assess">${esc(planSt.assessment)}</textarea></div>
          <div class="field ct-span2"><label>موانع الإجراء</label><textarea id="ctp_contra">${esc(planSt.contraindications)}</textarea></div>
        </div>
        <p class="ct-muted" style="margin:8px 0">المنجزة (${p.completed_sessions}) = الجلسات «المكتملة» فقط، والمتبقية (${p.remaining_sessions}) تُحسب تلقائياً.</p>
        <button type="button" class="btn small" id="ctPlanSave">حفظ الخطة</button>
      </div>

      ${isDoctor ? `<div class="card ct-card" style="margin-top:14px">
        <h4>التغير منذ بداية الخطة <span class="ct-muted">(أول قياس مسجل ← أحدث قياس)</span></h4>
        <div id="ctSince"></div>
      </div>` : ""}

      <div class="card ct-card" style="margin-top:14px">
        <h4>سجل الجلسات السابقة</h4>
        <div id="ctHistory" style="overflow-x:auto"></div>
      </div>`;
    renderMeasureRows();
    if (isDoctor) renderSince();
    renderHistory();
    wire();
  }

  function toLocalInput(iso) {
    const d = new Date(iso);
    return new Date(d - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  }

  function renderMeasureRows() {
    const keys = allowedKeys(st.areas);
    const labels = data.meta.measure_labels;
    document.getElementById("ctMeasRows").innerHTML = keys.map((k) => {
      const ref = previousRef(k);
      return `<tr><td>${esc(labels[k])}${ref ? `<span class="ct-ref">الجلسة ${ref.n}: ${esc(fmtNum(ref.v))}</span>` : ""}</td>
        <td><input type="text" inputmode="decimal" data-m="before" data-k="${k}" value="${esc(st.before[k] ?? "")}"></td>
        <td><input type="text" inputmode="decimal" data-m="after" data-k="${k}" value="${esc(st.after[k] ?? "")}"></td>
        <td id="ctd_${k}"></td></tr>`;
    }).join("");
    keys.forEach(updateDiff);
  }
  function updateDiff(k) {
    const b = num(st.before[k]), a = num(st.after[k]);
    const el = document.getElementById("ctd_" + k);
    if (!el) return;
    const diff = b == null || a == null || Number.isNaN(b) || Number.isNaN(a) ? null : a - b;
    const cls = diff == null ? "none" : diff < 0 ? "neg" : diff > 0 ? "pos" : "none";
    el.innerHTML = `<span class="ct-diff ${cls}">${fmtDiff(diff)}</span>`;
  }

  // مقارنة التغير منذ بداية الخطة: أول قياس مسجل لكل مؤشر مقابل أحدث قياس (من الجلسات المكتملة)
  function sinceRows() {
    const done = data.sessions.filter((s) => s.status === "completed");
    const labels = data.meta.measure_labels;
    return Object.keys(labels).map((k) => {
      let first = null, last = null, count = 0;
      done.forEach((s) => {
        [s.measures_before[k], s.measures_after[k]].forEach((v) => {
          if (v == null) return;
          count += 1;
          if (!first) first = { v, n: s.session_number };
          last = { v, n: s.session_number };
        });
      });
      // أقل من قيمتين مسجلتين: لا يوجد تغير يُقاس
      return { k, label: labels[k], first, last, diff: count >= 2 ? last.v - first.v : null };
    }).filter((r) => r.first);
  }
  function renderSince() {
    const rows = sinceRows();
    document.getElementById("ctSince").innerHTML = rows.length
      ? `<table class="ct-table"><thead><tr><th>القياس</th><th>أول قياس</th><th>أحدث قياس</th><th>التغير</th></tr></thead><tbody>${rows.map((r) => {
          const cls = r.diff == null ? "none" : r.diff < 0 ? "neg" : r.diff > 0 ? "pos" : "none";
          return `<tr><td>${esc(r.label)}</td><td>${esc(fmtNum(r.first.v))} <span class="ct-ref">جلسة ${r.first.n}</span></td><td>${esc(fmtNum(r.last.v))} <span class="ct-ref">جلسة ${r.last.n}</span></td><td><span class="ct-diff ${cls}">${fmtDiff(r.diff)}</span></td></tr>`;
        }).join("")}</tbody></table>`
      : `<div class="empty-state">لا توجد قياسات في جلسات مكتملة بعد.</div>`;
  }

  function renderHistory() {
    const rows = data.sessions;
    document.getElementById("ctHistory").innerHTML = rows.length
      ? `<table class="ct-table"><thead><tr><th>رقم الجلسة</th><th>التاريخ</th><th>الحالة</th><th>الجهاز</th><th>المنطقة</th><th>المدة (دقيقة)</th><th>ملاحظات</th>${isDoctor ? "<th>إجراءات</th>" : ""}</tr></thead><tbody>${rows.slice().reverse().map((s) => `
        <tr class="${s.id === editingId ? "ct-row-sel" : ""}"><td>${s.session_number}</td><td>${fmtDate(s.session_date)}${s.session_time ? " " + s.session_time : ""}</td>
        <td><span class="ct-status ${s.status}">${esc(s.status_label)}</span></td><td>${esc(s.device_name || "—")}</td><td>${esc(s.areas_label || "—")}</td>
        <td>${s.duration_minutes ?? "—"}</td><td style="text-align:right">${esc(s.notes || "—")}</td>
        ${isDoctor ? `<td class="ct-hist-actions"><button type="button" title="تعديل" data-edit="${s.id}">✏️</button><button type="button" title="حذف" data-del="${s.id}">🗑️</button></td>` : ""}</tr>`).join("")}</tbody></table>`
      : `<div class="empty-state">لا توجد جلسات مسجلة لهذا المريض بعد.</div>`;
  }

  function msg(text, kind) {
    const el = document.getElementById("ctMsg");
    if (!el) return;
    el.textContent = text;
    el.className = "msg " + (kind || "success");
    el.style.display = text ? "" : "none";
    if (text) el.scrollIntoView({ behavior: "smooth", block: "center" });
  }

  function wire() {
    const $ = (id) => document.getElementById(id);
    const bind = (id, key, ev) => $(id).addEventListener(ev || "input", (e) => { st[key] = e.target.value; setDirty(true, "session"); });
    bind("ct_date", "session_date"); bind("ct_time", "session_time"); bind("ct_duration", "duration_minutes");
    bind("ct_energy", "energy_value"); bind("ct_unit", "energy_unit"); bind("ct_notes", "notes");
    bind("ct_dnotes", "doctor_notes"); bind("ct_resp", "patient_response"); bind("ct_side", "side_effects");
    bind("ct_status", "status", "change"); bind("ct_proc", "procedure_type", "change");
    $("ct_device").addEventListener("change", (e) => {
      st.device_id = e.target.value;
      const dev = data.meta.devices.find((x) => x.id === Number(st.device_id));
      st.device_settings = {};
      if (dev && !st.energy_unit) st.energy_unit = dev.default_energy_unit;
      else if (dev && dev.default_energy_unit) st.energy_unit = dev.default_energy_unit;
      setDirty(true, "session"); keepScroll(render);
    });
    $("ct_areas").addEventListener("change", () => {
      st.areas = [...$("ct_areas").querySelectorAll("input:checked")].map((i) => i.value);
      setDirty(true, "session"); renderMeasureRows(); bindMeasureInputs();
    });
    root.querySelectorAll("[data-df]").forEach((el) => el.addEventListener("input", () => { st.device_settings[el.dataset.df] = el.value; setDirty(true, "session"); }));
    [["ctp_n", "planned_sessions"], ["ctp_next", "next"], ["ctp_assess", "assessment"], ["ctp_contra", "contraindications"]].forEach(([id, key]) =>
      $(id).addEventListener("input", (e) => { planSt[key] = e.target.value; setDirty(true, "plan"); }));
    bindMeasureInputs();

    $("ctSave").addEventListener("click", saveSession);
    $("ctNew").addEventListener("click", () => { if (confirmLeave()) { editingId = null; st = blankState(); setDirty(false, "session"); render(); window.scrollTo({ top: root.offsetTop, behavior: "smooth" }); } });
    if (isDoctor) $("ctPrint").addEventListener("click", () => {
      if (dirty && !confirm("توجد تغييرات غير محفوظة لن تظهر في التقرير. المتابعة؟")) return;
      window.open(`contour-report.html?id=${encodeURIComponent(patientId)}`, "_blank");
    });
    $("ctPlanSave").addEventListener("click", savePlan);
    root.querySelectorAll("[data-edit]").forEach((b) => b.addEventListener("click", () => {
      if (!confirmLeave()) return;
      const s = data.sessions.find((x) => x.id === Number(b.dataset.edit));
      editingId = s.id; st = stateFrom(s); setDirty(false, "session"); render();
      root.scrollIntoView({ behavior: "smooth", block: "start" });
    }));
    root.querySelectorAll("[data-del]").forEach((b) => b.addEventListener("click", () => deleteSession(Number(b.dataset.del))));
  }
  function bindMeasureInputs() {
    root.querySelectorAll("[data-m]").forEach((el) => el.addEventListener("input", () => {
      st[el.dataset.m][el.dataset.k] = el.value; setDirty(true, "session"); updateDiff(el.dataset.k);
    }));
  }
  function keepScroll(fn) { const y = window.scrollY; fn(); window.scrollTo(0, y); }
  function confirmLeave() { return !dirty || confirm("توجد تغييرات غير محفوظة ستضيع. المتابعة؟"); }

  function payload() {
    const keys = allowedKeys(st.areas);
    const pick = (o) => Object.fromEntries(keys.filter((k) => String(o[k] ?? "").trim() !== "").map((k) => [k, o[k]]));
    return {
      session_date: st.session_date, session_time: st.session_time || null, status: st.status,
      device_id: st.device_id || null, procedure_type: st.procedure_type, areas: st.areas,
      duration_minutes: st.duration_minutes, energy_value: st.energy_value, energy_unit: st.energy_unit,
      device_settings: st.device_settings, notes: st.notes,
      measures_before: pick(st.before), measures_after: pick(st.after),
      doctor_notes: st.doctor_notes, patient_response: st.patient_response, side_effects: st.side_effects,
    };
  }

  function planStateFrom(p) {
    return { planned_sessions: p.planned_sessions, next: p.next_session_at ? toLocalInput(p.next_session_at) : "",
             assessment: p.assessment, contraindications: p.contraindications };
  }
  async function reload(keepEditing, keepPlan) {
    data = await apiFetch(API);
    if (!keepEditing) { editingId = null; st = blankState(); }
    if (!keepPlan) planSt = planStateFrom(data.plan);
  }

  async function saveSession() {
    const btn = document.getElementById("ctSave");
    btn.disabled = true;
    try {
      if (editingId) await apiFetch(`${API}/sessions/${editingId}`, { method: "PUT", body: JSON.stringify(payload()) });
      else await apiFetch(`${API}/sessions`, { method: "POST", body: JSON.stringify(payload()) });
      const wasEdit = !!editingId;
      setDirty(false, "session");
      await reload(false, true);
      render();
      msg(wasEdit ? "تم حفظ تعديلات الجلسة." : "تم حفظ الجلسة.", "success");
    } catch (err) {
      msg(err.message, "error");
      btn.disabled = false;
    }
  }

  async function savePlan() {
    try {
      await apiFetch(`${API}/plan`, { method: "PUT", body: JSON.stringify({
        planned_sessions: planSt.planned_sessions, next_session_at: planSt.next ? new Date(planSt.next).toISOString() : null,
        assessment: planSt.assessment, contraindications: planSt.contraindications }) });
      data = await apiFetch(API);          // نموذج الجلسة (st) يبقى كما هو بتغييراته غير المحفوظة
      planSt = planStateFrom(data.plan);
      setDirty(false, "plan");
      render();
      msg("تم حفظ الخطة.", "success");
    } catch (err) { msg(err.message, "error"); }
  }

  async function deleteSession(id) {
    const s = data.sessions.find((x) => x.id === id);
    if (!confirm(`حذف الجلسة رقم ${s.session_number}؟ لا يمكن التراجع، ويُسجَّل الحذف في سجل العمليات.`)) return;
    try {
      await apiFetch(`${API}/sessions/${id}`, { method: "DELETE" });
      const wasEditing = editingId === id;
      await reload(!wasEditing, true);
      if (wasEditing) setDirty(false, "session");
      render();
      msg("تم حذف الجلسة.", "success");
    } catch (err) { msg(err.message, "error"); }
  }

  async function init() {
    if (loaded) return;
    root.innerHTML = '<div class="empty-state">جاري التحميل...</div>';
    try {
      await reload(false);
      loaded = true;
      render();
    } catch (err) {
      root.innerHTML = `<div class="msg error">${esc(err.message)}</div>`;
    }
  }
  document.querySelector('.tab-link[data-tab="contour"]').addEventListener("click", init);
  if (new URLSearchParams(location.search).get("tab") === "contour") document.querySelector('.tab-link[data-tab="contour"]').click();
})();
