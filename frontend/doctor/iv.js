// قسم «الخدمات العلاجية الوريدية | IV Therapy» داخل ملف المريض.
// السكرتيرة: تختار الخدمات وتكتب نوع الحديد فقط. الطبيبة: ترى النتائج وتعدّل وتحذف.
(function () {
  "use strict";
  if (typeof role === "undefined" || (role !== "doctor" && role !== "secretary")) return;
  const isDoctor = role === "doctor";
  const root = document.getElementById("ivRoot");
  if (!root) return;
  const API = `/api/patients/${patientId}/iv`;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const todayISO = () => { const d = new Date(); return new Date(d - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10); };
  const fmtDate = (iso) => { const [y, m, d] = iso.slice(0, 10).split("-"); return `${d}-${m}-${y}`; };

  let data = null, loaded = false, editingId = null, msg = "";
  let st = { session_date: todayISO(), services: [], iron_type: "", notes: "" };

  const nameOf = (k) => (data.meta.services.find((s) => s.key === k) || { name: k }).name;

  function render() {
    const iron = data.meta.iron_key;
    const boxes = data.meta.services.map((s) => `
      <label style="display:flex;gap:8px;align-items:flex-start;padding:8px 10px;border:1px solid #e3e3e3;border-radius:8px;cursor:pointer;">
        <input type="checkbox" data-svc="${s.key}" ${st.services.includes(s.key) ? "checked" : ""} style="margin-top:4px;">
        <span><b dir="ltr">${esc(s.name)}</b>${s.desc && (isDoctor || s.key !== iron) ? `<br><small style="color:#666;">${esc(s.desc)}</small>` : ""}</span>
      </label>
      ${isDoctor && s.key === iron && st.services.includes(iron) ? `
        <div style="grid-column:1/-1;margin:-2px 0 4px;">
          <input id="ivIron" type="text" maxlength="200" placeholder="اكتب نوع الحديد المستخدم" value="${esc(st.iron_type)}" style="width:100%;padding:8px;">
        </div>` : ""}`).join("");

    let history = "";
    if (isDoctor) {
      const rows = data.sessions.map((s) => `
        <tr>
          <td>${fmtDate(s.session_date)}</td>
          <td dir="ltr" style="text-align:left;">${s.services.map((k) => esc(nameOf(k)) + (k === iron && s.iron_type ? ` (${esc(s.iron_type)})` : "")).join("، ")}</td>
          <td>${esc(s.notes)}</td>
          <td>${esc(s.created_by)}</td>
          <td><button class="btn btn-sm" data-edit="${s.id}">تعديل</button> <button class="btn btn-sm" data-del="${s.id}">حذف</button></td>
        </tr>`).join("");
      history = `<h4 style="margin:20px 0 8px;">سجل الجلسات الوريدية</h4>
        ${rows ? `<div style="overflow:auto;"><table class="table" style="width:100%;"><thead><tr><th>التاريخ</th><th>الخدمات</th><th>ملاحظات</th><th>أدخلها</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>` : `<p style="color:#666;">لا توجد جلسات مسجلة.</p>`}`;
    }

    const fmtAt = (iso) => { const d = new Date(iso); return d.toLocaleString("en-GB", { hour12: false }).replace(",", ""); };
    const names = (ks) => ks.map((k) => esc(nameOf(k))).join("، ");
    const hrows = (data.history || []).map((h) => {
      let what = h.action === "update"
        ? [h.added.length ? `أُضيف: ${names(h.added)}` : "", h.removed.length ? `أُزيل: ${names(h.removed)}` : ""].filter(Boolean).join(" — ") || "تعديل بدون تغيير في الخدمات"
        : names(h.services);
      if (h.iron_type) what += ` — نوع الحديد: ${esc(h.iron_type)}`;
      return `<tr><td dir="ltr" style="text-align:right;">${fmtAt(h.at)}</td><td>${esc(h.action_label)}</td><td>${h.session_date ? fmtDate(h.session_date) : "—"}</td><td dir="ltr" style="text-align:left;">${what}</td><td>${esc(h.actor)}${h.actor_role === "doctor" ? " (الطبيبة)" : ""}</td></tr>`;
    }).join("");
    history += `<h4 style="margin:20px 0 8px;">سجل التغييرات (History) — الأحدث أولًا</h4>
      ${hrows ? `<div style="overflow:auto;"><table class="table" style="width:100%;"><thead><tr><th>وقت التغيير</th><th>الإجراء</th><th>تاريخ الجلسة</th><th>التفاصيل</th><th>بواسطة</th></tr></thead><tbody>${hrows}</tbody></table></div>` : `<p style="color:#666;">لا توجد تغييرات مسجلة.</p>`}`;

    root.innerHTML = `
      <h3 style="margin:0 0 12px;">الخدمات العلاجية الوريدية | IV Therapy</h3>
      ${msg ? `<div style="background:#e8f6ec;padding:8px 12px;border-radius:8px;margin-bottom:10px;">${esc(msg)}</div>` : ""}
      <div style="margin-bottom:10px;"><label>التاريخ <input id="ivDate" type="date" value="${esc(st.session_date)}"></label>
        ${editingId ? `<b style="margin-inline-start:12px;">تعديل سجل</b>` : ""}</div>
      <div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:8px;">${boxes}</div>
      <textarea id="ivNotes" rows="2" placeholder="ملاحظات (اختياري)" style="width:100%;margin-top:10px;padding:8px;">${esc(st.notes)}</textarea>
      <div id="ivErr" style="color:#b00020;margin-top:6px;"></div>
      <div style="margin-top:8px;"><button class="btn btn-primary" id="ivSave">${editingId ? "حفظ التعديل" : "حفظ"}</button>
        ${editingId ? `<button class="btn" id="ivCancel">إلغاء</button>` : ""}</div>
      ${history}`;

    root.querySelectorAll("[data-svc]").forEach((cb) => cb.addEventListener("change", () => {
      readForm();
      st.services = cb.checked ? [...st.services, cb.dataset.svc] : st.services.filter((k) => k !== cb.dataset.svc);
      render();
    }));
    document.getElementById("ivSave").addEventListener("click", save);
    const c = document.getElementById("ivCancel");
    if (c) c.addEventListener("click", () => { editingId = null; reset(); render(); });
    root.querySelectorAll("[data-edit]").forEach((b) => b.addEventListener("click", () => {
      const s = data.sessions.find((x) => x.id === Number(b.dataset.edit));
      editingId = s.id; msg = "";
      st = { session_date: s.session_date, services: [...s.services], iron_type: s.iron_type, notes: s.notes };
      render(); window.scrollTo({ top: root.offsetTop, behavior: "smooth" });
    }));
    root.querySelectorAll("[data-del]").forEach((b) => b.addEventListener("click", async () => {
      if (!confirm("حذف هذا السجل نهائيًا؟")) return;
      try { await apiFetch(`${API}/sessions/${b.dataset.del}`, { method: "DELETE" }); await load(); }
      catch (e) { alert(e.message || "تعذر الحذف"); }
    }));
  }

  function reset() { st = { session_date: todayISO(), services: [], iron_type: "", notes: "" }; }
  function readForm() {
    const g = (id) => document.getElementById(id);
    if (g("ivDate")) st.session_date = g("ivDate").value;
    if (g("ivIron")) st.iron_type = g("ivIron").value;
    if (g("ivNotes")) st.notes = g("ivNotes").value;
  }

  async function save() {
    readForm();
    const err = document.getElementById("ivErr");
    const btn = document.getElementById("ivSave");
    btn.disabled = true;
    try {
      const url = editingId ? `${API}/sessions/${editingId}` : `${API}/sessions`;
      await apiFetch(url, { method: editingId ? "PUT" : "POST", body: JSON.stringify(st) });
      msg = editingId ? "تم حفظ التعديل" : "تم الحفظ";
      editingId = null; reset();
      await load();
    } catch (e) {
      err.textContent = (e && (e.message || e.detail)) || "تعذر الحفظ";
      btn.disabled = false;
    }
  }

  async function load() {
    data = await apiFetch(API);
    render();
  }
  async function init() {
    if (loaded) return;
    try { await load(); loaded = true; }
    catch (e) { root.innerHTML = `<p style="color:#b00020;">تعذر تحميل القسم</p>`; }
  }
  document.querySelector('.tab-link[data-tab="iv"]').addEventListener("click", init);
  if (new URLSearchParams(location.search).get("tab") === "iv") document.querySelector('.tab-link[data-tab="iv"]').click();
})();
