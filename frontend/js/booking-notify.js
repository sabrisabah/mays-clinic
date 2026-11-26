// Staff notification bell for online booking requests.
// Usage: <span id="bookingBell"></span> in the topbar nav, then
// BookingBell.mount("bookingBell", "../secretary/") after api.js.
// Polls lightly every 25 s (the project has no websocket/push channel).
const BookingBell = (() => {
  let root, base, timer, lastUnread = null;

  function esc(s) { const d = document.createElement("div"); d.textContent = s == null ? "" : String(s); return d.innerHTML; }
  function ago(iso) {
    const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
    if (s < 60) return "الآن";
    if (s < 3600) return `قبل ${Math.floor(s / 60)} د`;
    if (s < 86400) return `قبل ${Math.floor(s / 3600)} س`;
    return new Date(iso).toLocaleDateString("ar-IQ", { day: "numeric", month: "short" });
  }

  function injectStyle() {
    if (document.getElementById("bb-style")) return;
    const st = document.createElement("style");
    st.id = "bb-style";
    st.textContent = `
      .bb-wrap{position:relative}
      .bb-btn{position:relative;background:rgba(255,255,255,.15);border:none;color:#fff;border-radius:50%;width:38px;height:38px;cursor:pointer;font-size:1.1rem;display:grid;place-items:center}
      .bb-btn:focus-visible{outline:3px solid #ba9837;outline-offset:2px}
      .bb-count{position:absolute;top:-4px;left:-4px;min-width:20px;height:20px;border-radius:10px;background:#ba9837;color:#fff;font-size:.72rem;font-weight:800;display:none;align-items:center;justify-content:center;padding:0 5px;border:2px solid #2e6752}
      .bb-count.show{display:flex}
      .bb-panel{position:absolute;top:46px;left:0;width:min(360px,92vw);background:#fff;color:#23312d;border-radius:14px;box-shadow:0 14px 40px rgba(0,0,0,.22);display:none;z-index:1000;overflow:hidden;border-top:4px solid #ba9837}
      .bb-panel.open{display:block}
      .bb-head{display:flex;justify-content:space-between;align-items:center;padding:10px 14px;border-bottom:1px solid #e6ece9;font-weight:700;color:#174c3b}
      .bb-head button{background:none;border:none;color:#2e6752;cursor:pointer;font-family:inherit;font-size:.8rem;text-decoration:underline}
      .bb-list{max-height:60vh;overflow:auto}
      .bb-item{display:block;padding:10px 14px;border-bottom:1px solid #f0f3f1;text-decoration:none;color:inherit;font-size:.86rem;line-height:1.55}
      .bb-item.unread{background:#f3f8f5;border-right:4px solid #2e6752}
      .bb-item:hover{background:#eaf2ed}
      .bb-type{display:inline-block;font-weight:800;font-size:.75rem;border-radius:6px;padding:1px 7px;margin-inline-end:4px}
      .bb-type.online{background:#f7efd6;color:#8a6d1c}.bb-type.clinic{background:#e3efe9;color:#174c3b}
      .bb-time{display:block;color:#6b7d78;font-size:.75rem;margin-top:2px}
      .bb-foot{display:block;text-align:center;padding:10px;font-weight:700;color:#2e6752;text-decoration:none;font-size:.86rem}
      .bb-empty{padding:18px;text-align:center;color:#6b7d78;font-size:.86rem}
      .bb-toast{position:fixed;bottom:18px;left:18px;background:#174c3b;color:#fff;padding:12px 16px;border-radius:12px;box-shadow:0 10px 26px rgba(0,0,0,.25);z-index:2000;font-size:.9rem;max-width:min(380px,90vw);border-right:4px solid #ba9837}
      .bb-toast a{color:#f4e7bf;font-weight:700}`;
    document.head.appendChild(st);
  }

  function toast(text) {
    const t = document.createElement("div");
    t.className = "bb-toast";
    t.innerHTML = `🔔 ${esc(text)} — <a href="${base}bookings.html">عرض الطلبات</a>`;
    document.body.appendChild(t);
    setTimeout(() => t.remove(), 7000);
  }

  async function refresh() {
    let data;
    try { data = await apiFetch("/api/booking/staff/notifications"); } catch (e) { return; }
    if (!data) return;
    const c = root.querySelector(".bb-count");
    c.textContent = data.unread > 99 ? "99+" : data.unread;
    c.classList.toggle("show", data.unread > 0);
    root.querySelector(".bb-btn").setAttribute("aria-label", `إشعارات طلبات الحجز — غير مقروءة: ${data.unread}`);
    if (lastUnread !== null && data.unread > lastUnread && data.items.length && !data.items[0].is_read) toast(data.items[0].message);
    lastUnread = data.unread;
    const list = root.querySelector(".bb-list");
    if (!data.items.length) { list.innerHTML = `<div class="bb-empty">لا توجد إشعارات بعد</div>`; return; }
    list.innerHTML = data.items.map((n) => `
      <a class="bb-item ${n.is_read ? "" : "unread"}" href="${base}booking.html?id=${encodeURIComponent(n.booking_id || "")}" data-id="${n.id}">
        ${n.visit_type ? `<span class="bb-type ${n.visit_type}">${n.visit_type === "online" ? "أونلاين" : "زيارة العيادة"}</span>` : ""}
        ${esc(n.message)}
        <span class="bb-time">${ago(n.created_at)} · فتح الطلب ←</span>
      </a>`).join("");
  }

  function mount(elId, secretaryBase) {
    root = document.getElementById(elId);
    if (!root) return;
    base = secretaryBase || "";
    injectStyle();
    root.className = "bb-wrap";
    root.innerHTML = `
      <button type="button" class="bb-btn" aria-haspopup="true" aria-expanded="false" title="طلبات الحجز">🔔<span class="bb-count"></span></button>
      <div class="bb-panel" role="menu">
        <div class="bb-head"><span>طلبات الحجز الإلكتروني</span><button type="button" class="bb-readall">تعليم الكل كمقروء</button></div>
        <div class="bb-list"><div class="bb-empty">…</div></div>
        <a class="bb-foot" href="${base}bookings.html">كل الطلبات</a>
      </div>`;
    const btn = root.querySelector(".bb-btn"), panel = root.querySelector(".bb-panel");
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const open = panel.classList.toggle("open");
      btn.setAttribute("aria-expanded", open);
      if (open) refresh();
    });
    document.addEventListener("click", (e) => { if (!root.contains(e.target)) panel.classList.remove("open"); });
    root.querySelector(".bb-readall").addEventListener("click", async () => {
      try { await apiFetch("/api/booking/staff/notifications", { method: "POST", body: JSON.stringify({ all: true }) }); } catch (e) {}
      refresh();
    });
    refresh();
    clearInterval(timer);
    timer = setInterval(() => { if (!document.hidden) refresh(); }, 25000);
    document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
  }

  return { mount, refresh };
})();
