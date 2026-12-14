// VisitBoard — shared attendance UI for the secretary board and the
// doctor's queue (design: docs/superpowers/specs/2026-12-14-clinic-attendance-design.md).
//
// The pure functions (actionsFor, cards, queryFor, rowHtml, wallNowMs) are
// unit-tested with `node --test frontend/js/visits.test.mjs`. Buttons are a
// convenience only — every rule is enforced again by the server.
//
// Time convention: a visit's scheduled_at is the Baghdad wall-clock time
// stored as if it were UTC (same as Assessment.visit_date), so it is
// compared with wallNowMs(), never with Date.now(). Real event timestamps
// (checked_in_at, ...) are shown in Asia/Baghdad via Intl.
(function (root) {
  "use strict";

  const BAGHDAD_OFFSET_MS = 3 * 60 * 60 * 1000; // Iraq has no DST

  const ACTION_LABELS = {
    check_in: "✅ المريض وصل",
    no_show: "🚫 لم يحضر",
    reschedule: "📅 تأجيل",
    cancel: "✖ إلغاء",
    open_booking: "📥 صفحة الحجز",
    late_arrival: "↩ وصل متأخراً",
    start: "▶ بدء المعاينة",
    complete: "✔ إنهاء الزيارة",
    correct: "✏ تصحيح الحالة",
    open_file: "فتح الملف",
    open_invoice: "🧾 الفاتورة",
  };

  const STATUS_BADGE = {
    confirmed: "gray", checked_in: "orange", in_progress: "orange", completed: "green",
    no_show: "red", cancelled: "red", rescheduled: "gray", needs_review: "orange",
  };

  const PAYMENT_BADGE = {
    paid: ["green", "مدفوعة"], partial: ["orange", "مدفوعة جزئياً"],
    unpaid: ["red", "غير مدفوعة"], none: ["gray", "بدون فاتورة"],
  };

  const STATUS_OPTIONS = [
    ["confirmed", "مؤكد"], ["checked_in", "وصل"], ["in_progress", "قيد المعاينة"], ["completed", "مكتملة"],
    ["no_show", "لم يحضر"], ["cancelled", "ملغى"], ["needs_review", "يحتاج مراجعة"],
  ];

  function escapeHtml(s) {
    return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  // Baghdad clock time expressed as UTC ms — comparable with scheduled_at.
  function wallNowMs(realMs) {
    return (realMs ?? Date.now()) + BAGHDAD_OFFSET_MS;
  }

  function isOverdue(visit, nowWallMs, graceMinutes) {
    if (!visit.scheduled_at) return false;
    return new Date(visit.scheduled_at).getTime() + graceMinutes * 60000 <= nowWallMs;
  }

  function actionsFor(visit, role, nowWallMs, graceMinutes) {
    const acts = [];
    const fromBooking = !!visit.booking_id;
    switch (visit.status) {
      case "confirmed":
        acts.push("check_in");
        if (isOverdue(visit, nowWallMs, graceMinutes)) acts.push("no_show");
        if (fromBooking) acts.push("open_booking"); else acts.push("reschedule", "cancel");
        break;
      case "needs_review":
        acts.push("check_in", "no_show");
        acts.push(fromBooking ? "open_booking" : "cancel");
        break;
      case "no_show":
        acts.push("late_arrival");
        break;
      case "checked_in":
        if (role === "doctor") acts.push("start", "complete");
        break;
      case "in_progress":
        if (role === "doctor") acts.push("complete");
        break;
    }
    if (role === "doctor") acts.push("correct");
    acts.push("open_file", "open_invoice");
    return acts;
  }

  const CARD_DEFS = [
    ["total", "إجمالي مواعيد اليوم"], ["confirmed", "المؤكدة"], ["attended", "حضروا"], ["no_show", "لم يحضروا"],
    ["cancelled", "الملغاة"], ["waiting", "بانتظار المعاينة"], ["completed", "الزيارات المكتملة"],
  ];

  function cards(summary) {
    return CARD_DEFS.map(([key, label]) => ({ key, label, value: (summary && summary[key]) || 0 }));
  }

  function queryFor(filters) {
    const f = filters || {};
    const parts = [];
    const add = (k, v) => { v = (v ?? "").toString().trim(); if (v) parts.push(`${k}=${encodeURIComponent(v)}`); };
    if (f.period === "custom") { add("date_from", f.date_from); add("date_to", f.date_to); }
    else add("period", f.period);
    add("status", f.status);
    add("visit_type", f.visit_type);
    add("payment", f.payment);
    add("q", f.q);
    return parts.length ? "?" + parts.join("&") : "";
  }

  function fmtInstant(iso) {
    if (!iso) return "";
    return new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Baghdad", hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(iso));
  }

  function actionHtml(visit, act) {
    const label = ACTION_LABELS[act];
    if (act === "open_file") return `<a class="btn small secondary" href="../doctor/patient.html?id=${visit.patient_id}">${label}</a>`;
    if (act === "open_invoice") {
      // Linked invoice → open it; otherwise the patient's invoices tab, which
      // creates the next invoice already linked to this visit.
      const href = visit.invoice_id
        ? `../doctor/invoice.html?id=${encodeURIComponent(visit.invoice_id)}`
        : `../doctor/patient.html?id=${visit.patient_id}&tab=invoices&visit=${visit.id}`;
      return `<a class="btn small secondary" href="${href}">${label}</a>`;
    }
    if (act === "open_booking") return `<a class="btn small secondary" href="../secretary/booking.html?id=${encodeURIComponent(visit.booking_id)}">${label}</a>`;
    const primary = act === "check_in" || act === "start" || act === "complete";
    return `<button type="button" class="btn small ${primary ? "" : "secondary"}" data-act="${act}" data-vid="${visit.id}">${label}</button>`;
  }

  function rowHtml(visit, role, nowWallMs, graceMinutes) {
    const when = visit.scheduled_time
      ? `${escapeHtml(visit.scheduled_time)}<div class="vb-sub">${escapeHtml(visit.scheduled_date)}</div>`
      : `<span class="vb-sub">بدون حجز</span>`;
    const arrived = visit.checked_in_at ? fmtInstant(visit.checked_in_at) : "-";
    const late = visit.status === "confirmed" && isOverdue(visit, nowWallMs, graceMinutes)
      ? `<div class="vb-late">⚠ تجاوز موعده</div>` : "";
    const note = visit.status_note ? `<div class="vb-sub" title="سبب التصحيح">${escapeHtml(visit.status_note)}</div>` : "";
    const acts = actionsFor(visit, role, nowWallMs, graceMinutes).map((a) => actionHtml(visit, a)).join("");
    const pay = PAYMENT_BADGE[visit.payment_state];
    const payHtml = pay ? `<div><span class="badge ${pay[0]}">${pay[1]}</span></div>` : "";
    return `
      <tr data-vid="${visit.id}">
        <td>${when}</td>
        <td><strong>${escapeHtml(visit.patient_name)}</strong><div class="vb-sub">${escapeHtml(visit.patient_file_number)}</div></td>
        <td>${escapeHtml(visit.patient_phone || "-")}</td>
        <td>${escapeHtml(visit.visit_type_label)}${visit.booking_id ? `<div class="vb-sub">حجز إلكتروني</div>` : ""}</td>
        <td><span class="badge ${STATUS_BADGE[visit.status] || "gray"}">${escapeHtml(visit.status_label)}</span>${late}${note}</td>
        <td>${arrived}${payHtml}</td>
        <td><div class="vb-actions">${acts}</div></td>
      </tr>`;
  }

  function tableHtml(visits, role, nowWallMs, graceMinutes, emptyText) {
    if (!visits.length) return `<div class="empty-state">${escapeHtml(emptyText || "لا توجد زيارات.")}</div>`;
    return `
      <table class="vb-table">
        <thead><tr><th>الموعد</th><th>المريض</th><th>الهاتف</th><th>النوع</th><th>الحالة</th><th>الوصول / الدفع</th><th></th></tr></thead>
        <tbody>${visits.map((v) => rowHtml(v, role, nowWallMs, graceMinutes)).join("")}</tbody>
      </table>`;
  }

  function cardsHtml(summary) {
    return `<div class="vb-cards">${cards(summary).map((c) =>
      `<div class="vb-card vb-${c.key}"><div class="vb-card-value">${c.value}</div><div class="vb-card-label">${escapeHtml(c.label)}</div></div>`
    ).join("")}</div>`;
  }

  // ---------------- browser-only: modal + actions ----------------

  const STYLE = `
    .vb-cards { display:grid; grid-template-columns:repeat(auto-fit, minmax(120px, 1fr)); gap:10px; margin-bottom:14px; }
    .vb-card { background:var(--primary-light); border-radius:10px; padding:10px 12px; text-align:center; }
    .vb-card-value { font-size:1.6rem; font-weight:800; color:var(--primary-dark); }
    .vb-card-label { font-size:.78rem; color:var(--muted); }
    .vb-no_show .vb-card-value, .vb-cancelled .vb-card-value { color:var(--danger); }
    .vb-sub { font-size:.72rem; color:var(--muted); }
    .vb-late { font-size:.72rem; color:var(--danger); font-weight:700; }
    .vb-actions { display:flex; flex-wrap:wrap; gap:5px; }
    .vb-table td:first-child, .vb-table .badge { white-space:nowrap; }
    .vb-actions .btn { padding:5px 8px; font-size:.76rem; }
    .vb-scroll { overflow-x:auto; }
    .vb-modal-back { position:fixed; inset:0; background:rgba(0,0,0,.35); display:flex; align-items:center; justify-content:center; z-index:1000; }
    .vb-modal { background:#fff; border-radius:12px; padding:18px; width:min(420px, 92vw); box-shadow:var(--shadow); }
    .vb-modal h4 { margin:0 0 12px; }
    .vb-modal label { display:block; font-size:.82rem; margin:8px 0 4px; }
    .vb-modal input, .vb-modal select, .vb-modal textarea { width:100%; box-sizing:border-box; padding:8px; border:1px solid var(--border); border-radius:6px; font-family:inherit; }
    .vb-modal .vb-err { color:var(--danger); font-size:.8rem; min-height:1em; margin-top:6px; }
  `;

  function injectStyle(doc) {
    if (doc.getElementById("vb-style")) return;
    const s = doc.createElement("style");
    s.id = "vb-style";
    s.textContent = STYLE;
    doc.head.appendChild(s);
  }

  // Small in-page dialog (no browser alert/prompt). Resolves to an object of
  // field values, or null if dismissed.
  function ask({ title, message, fields = [], okLabel = "تأكيد" }) {
    const doc = root.document;
    injectStyle(doc);
    return new Promise((resolve) => {
      const back = doc.createElement("div");
      back.className = "vb-modal-back";
      const inputs = fields.map((f) => {
        const id = `vb-f-${f.name}`;
        let control;
        if (f.type === "select") control = `<select id="${id}">${f.options.map(([v, l]) => `<option value="${escapeHtml(v)}">${escapeHtml(l)}</option>`).join("")}</select>`;
        else if (f.type === "textarea") control = `<textarea id="${id}" rows="2"></textarea>`;
        else control = `<input id="${id}" type="${f.type || "text"}" value="${escapeHtml(f.value || "")}">`;
        return `<label for="${id}">${escapeHtml(f.label)}</label>${control}`;
      }).join("");
      back.innerHTML = `
        <div class="vb-modal" role="dialog" aria-modal="true">
          <h4>${escapeHtml(title)}</h4>
          ${message ? `<p style="margin:0 0 8px;">${escapeHtml(message)}</p>` : ""}
          ${inputs}
          <div class="vb-err"></div>
          <div class="btn-row" style="margin-top:12px;">
            <button type="button" class="btn small" data-ok>${escapeHtml(okLabel)}</button>
            <button type="button" class="btn small secondary" data-cancel>رجوع</button>
          </div>
        </div>`;
      doc.body.appendChild(back);
      const close = (val) => { back.remove(); resolve(val); };
      back.querySelector("[data-cancel]").onclick = () => close(null);
      back.addEventListener("click", (e) => { if (e.target === back) close(null); });
      back.querySelector("[data-ok]").onclick = () => {
        const values = {};
        for (const f of fields) {
          const v = back.querySelector(`#vb-f-${f.name}`).value.trim();
          if (f.required && !v) { back.querySelector(".vb-err").textContent = `${f.label} مطلوب`; return; }
          values[f.name] = v;
        }
        close(values);
      };
      const first = back.querySelector("input, select, textarea, [data-ok]");
      if (first) first.focus();
    });
  }

  async function post(visitId, body) {
    return root.apiFetch(`/api/visits/${visitId}/action`, { method: "POST", body: JSON.stringify(body) });
  }

  async function runAction(visit, act) {
    const name = visit.patient_name;
    let body = null;
    if (act === "check_in") body = { action: "check_in" };
    else if (act === "start") body = { action: "start" };
    else if (act === "complete") {
      if (!(await ask({ title: "إنهاء الزيارة", message: `إنهاء زيارة ${name}؟` }))) return false;
      body = { action: "complete" };
    } else if (act === "no_show") {
      if (!(await ask({ title: "لم يحضر", message: `تسجيل ${name} «لم يحضر» لموعد ${visit.scheduled_date} ${visit.scheduled_time}؟` }))) return false;
      body = { action: "no_show" };
    } else if (act === "cancel") {
      const v = await ask({ title: "إلغاء الموعد", message: name, fields: [{ name: "reason", label: "سبب الإلغاء", type: "textarea" }], okLabel: "إلغاء الموعد" });
      if (!v) return false;
      body = { action: "cancel", reason: v.reason };
    } else if (act === "reschedule") {
      const v = await ask({
        title: "تأجيل الموعد", message: name, okLabel: "حفظ الموعد الجديد",
        fields: [{ name: "scheduled_date", label: "التاريخ", type: "date", required: true, value: visit.scheduled_date },
                 { name: "scheduled_time", label: "الوقت", type: "time", required: true, value: visit.scheduled_time }],
      });
      if (!v) return false;
      body = { action: "reschedule", ...v };
    } else if (act === "late_arrival") {
      const v = await ask({ title: "وصل متأخراً", message: name, fields: [{ name: "reason", label: "السبب", type: "textarea", required: true }] });
      if (!v) return false;
      body = { action: "correct", status: "checked_in", reason: v.reason };
    } else if (act === "correct") {
      const v = await ask({
        title: "تصحيح حالة الزيارة", message: name,
        fields: [{ name: "status", label: "الحالة الصحيحة", type: "select", options: STATUS_OPTIONS },
                 { name: "reason", label: "سبب التصحيح", type: "textarea", required: true }],
      });
      if (!v) return false;
      body = { action: "correct", status: v.status, reason: v.reason };
    }
    if (!body) return false;
    await post(visit.id, body);
    return true;
  }

  // Renders `visits` into `el` and wires its buttons. opts: {role, grace, onChanged, emptyText}
  function render(el, visits, opts) {
    injectStyle(root.document);
    el._vbVisits = new Map(visits.map((v) => [String(v.id), v]));
    el.classList.add("vb-scroll");
    el.innerHTML = tableHtml(visits, opts.role, wallNowMs(), opts.grace ?? 30, opts.emptyText);
    if (el._vbWired) { el._vbOpts = opts; return; }
    el._vbWired = true;
    el._vbOpts = opts;
    el.addEventListener("click", async (e) => {
      const btn = e.target.closest("button[data-act]");
      if (!btn || !el.contains(btn)) return;
      const visit = el._vbVisits.get(btn.dataset.vid);
      if (!visit) return;
      btn.disabled = true;
      try {
        if (await runAction(visit, btn.dataset.act) && el._vbOpts.onChanged) await el._vbOpts.onChanged();
      } catch (err) {
        await ask({ title: "تعذّر تنفيذ الإجراء", message: err.message, okLabel: "حسناً" });
      } finally {
        btn.disabled = false;
      }
    });
  }

  const VisitBoard = {
    escapeHtml, wallNowMs, actionsFor, cards, queryFor, rowHtml, tableHtml, cardsHtml, fmtInstant,
    render, ask, injectStyle, ACTION_LABELS,
  };
  if (typeof module !== "undefined" && module.exports) module.exports = VisitBoard;
  else root.VisitBoard = VisitBoard;
})(typeof window !== "undefined" ? window : globalThis);
