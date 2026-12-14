// Unit tests for the pure parts of VisitBoard. Run: node --test frontend/js/visits.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const VB = require("./visits.js");

const NOW = Date.UTC(2026, 11, 14, 10, 0); // 10:00 wall clock
const at = (h, m = 0) => new Date(Date.UTC(2026, 11, 14, h, m)).toISOString();
const visit = (over) => ({
  id: 7, patient_id: 3, patient_name: "سارة", patient_file_number: "M-1", patient_phone: "0770",
  status: "confirmed", status_label: "مؤكد", visit_type: "clinic", visit_type_label: "زيارة العيادة",
  scheduled_at: at(9, 0), scheduled_date: "2026-12-14", scheduled_time: "09:00", booking_id: null, ...over,
});

test("actions_by_role", () => {
  const waiting = visit({ status: "checked_in" });
  assert.deepEqual(VB.actionsFor(waiting, "secretary", NOW, 30), ["open_file", "open_invoice"]);
  assert.deepEqual(VB.actionsFor(waiting, "doctor", NOW, 30), ["start", "complete", "correct", "open_file", "open_invoice"]);
  const seen = visit({ status: "in_progress" });
  assert.deepEqual(VB.actionsFor(seen, "secretary", NOW, 30), ["open_file", "open_invoice"]);
  assert.deepEqual(VB.actionsFor(seen, "doctor", NOW, 30), ["complete", "correct", "open_file", "open_invoice"]);
  const missed = visit({ status: "no_show" });
  assert.deepEqual(VB.actionsFor(missed, "secretary", NOW, 30), ["late_arrival", "open_file", "open_invoice"]);
  // the doctor has every secretary action too
  assert.deepEqual(VB.actionsFor(visit({}), "doctor", NOW, 30).slice(0, 4), ["check_in", "no_show", "reschedule", "cancel"]);
});

test("no_show_hidden_before_grace", () => {
  const v = visit({ scheduled_at: at(9, 45) }); // 15 min late, grace 30
  assert.deepEqual(VB.actionsFor(v, "secretary", NOW, 30), ["check_in", "reschedule", "cancel", "open_file", "open_invoice"]);
  const late = visit({ scheduled_at: at(9, 30) }); // exactly at grace
  assert.ok(VB.actionsFor(late, "secretary", NOW, 30).includes("no_show"));
});

test("booking_visit_links_to_booking_page", () => {
  const acts = VB.actionsFor(visit({ booking_id: "abc", scheduled_at: at(12) }), "secretary", NOW, 30);
  assert.deepEqual(acts, ["check_in", "open_booking", "open_file", "open_invoice"]);
  const review = VB.actionsFor(visit({ status: "needs_review", booking_id: "abc" }), "secretary", NOW, 30);
  assert.deepEqual(review, ["check_in", "no_show", "open_booking", "open_file", "open_invoice"]);
  const html = VB.rowHtml(visit({ booking_id: "abc" }), "secretary", NOW, 30);
  assert.match(html, /booking\.html\?id=abc/);
});

test("cards_order_and_labels", () => {
  const cards = VB.cards({ total: 9, confirmed: 3, attended: 4, no_show: 1, cancelled: 1, waiting: 2, completed: 2, in_progress: 0 });
  assert.deepEqual(cards.map((c) => c.key), ["total", "confirmed", "attended", "no_show", "cancelled", "waiting", "completed"]);
  assert.deepEqual(cards.map((c) => c.value), [9, 3, 4, 1, 1, 2, 2]);
  assert.equal(cards[2].label, "حضروا");
});

test("query_skips_empty", () => {
  assert.equal(VB.queryFor({ period: "today", status: "", visit_type: "online", q: " ميس " }), "?period=today&visit_type=online&q=%D9%85%D9%8A%D8%B3");
  assert.equal(VB.queryFor({ period: "custom", date_from: "2026-12-01", date_to: "2026-12-05" }), "?date_from=2026-12-01&date_to=2026-12-05");
  assert.equal(VB.queryFor({}), "");
});

test("escapes_patient_name", () => {
  const html = VB.rowHtml(visit({ patient_name: "<b>x</b>" }), "secretary", NOW, 30);
  assert.ok(html.includes("&lt;b&gt;x&lt;/b&gt;"));
  assert.ok(!html.includes("<b>x</b>"));
});

test("wall_now_is_baghdad_clock_as_utc", () => {
  const real = Date.UTC(2026, 11, 14, 7, 0); // 07:00Z = 10:00 Baghdad
  assert.equal(VB.wallNowMs(real), Date.UTC(2026, 11, 14, 10, 0));
});

test("open_invoice_links_to_linked_invoice", () => {
  const linked = VB.rowHtml(visit({ status: "completed", invoice_id: 42 }), "secretary", NOW, 30);
  assert.match(linked, /invoice\.html\?id=42/);
  const unlinked = VB.rowHtml(visit({ status: "completed", invoice_id: null }), "secretary", NOW, 30);
  assert.match(unlinked, /patient\.html\?id=3&tab=invoices&visit=7/);
});

test("payment_badge", () => {
  assert.match(VB.rowHtml(visit({ status: "completed", payment_state: "paid" }), "secretary", NOW, 30), /مدفوعة/);
  assert.match(VB.rowHtml(visit({ status: "completed", payment_state: "partial" }), "secretary", NOW, 30), /مدفوعة جزئياً/);
  assert.match(VB.rowHtml(visit({ status: "completed", payment_state: "none" }), "secretary", NOW, 30), /بدون فاتورة/);
  assert.equal(VB.queryFor({ period: "today", payment: "unpaid" }), "?period=today&payment=unpaid");
});
