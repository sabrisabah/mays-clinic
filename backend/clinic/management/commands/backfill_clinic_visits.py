"""Backfill ClinicVisit rows for appointments recorded before ClinicVisit
existed. Dry run by default — read the report, then run with --apply.

    python manage.py backfill_clinic_visits                 # report only
    python manage.py backfill_clinic_visits --apply         # write
    python manage.py backfill_clinic_visits --apply --link-invoices
    python manage.py backfill_clinic_visits --rollback      # undo untouched rows

Before --apply on production: python manage.py backup_db --label pre-backfill
(and download a copy off the server). Rules: clinic/visit_backfill.py.
The report shows ids and file numbers only — no names or phone numbers.

--deploy-hook (used by railway.toml on every deploy): prints counts only,
applies only when the MAYS_BACKFILL_APPLY=1 variable is set, and never
fails the deploy.
"""
import os

from django.core.management.base import BaseCommand, CommandError

from clinic.visit_backfill import apply_plan, plan_backfill, rollback as rollback_backfill

COUNTERS = ("future_confirmed", "past_needs_review", "checked_in_flag", "duplicates",
            "already_migrated", "ignored_registration_dates", "linkable_invoices")


class Command(BaseCommand):
    help = "Create ClinicVisit rows for older appointments (dry run unless --apply)."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="write the planned rows")
        parser.add_argument("--link-invoices", action="store_true", help="with --apply: link reliably matching invoices")
        parser.add_argument("--rollback", action="store_true", help="delete backfilled rows not touched since")
        parser.add_argument("--details", type=int, default=200, help="max detail lines to print")
        parser.add_argument("--deploy-hook", action="store_true",
                            help="deploy-time mode: counts only, apply iff MAYS_BACKFILL_APPLY=1, never raises")

    def handle(self, *args, apply, link_invoices, rollback: bool, details, deploy_hook, **opts):
        if deploy_hook:
            try:
                return self._run(apply=os.environ.get("MAYS_BACKFILL_APPLY") == "1", link_invoices=False,
                                 rollback=False, details=0)
            except Exception as exc:  # report only — a deploy must never fail because of this
                self.stdout.write(f"backfill_clinic_visits: skipped ({type(exc).__name__})")
                return
        return self._run(apply=apply, link_invoices=link_invoices, rollback=rollback, details=details)

    def _run(self, *, apply, link_invoices, rollback, details):
        if rollback and apply:
            raise CommandError("--rollback and --apply can't be combined")
        if link_invoices and not apply:
            raise CommandError("--link-invoices needs --apply")
        w = self.stdout.write
        if rollback:
            deleted, kept, unlinked = rollback_backfill()
            w("ROLLBACK")
            w(f"deleted: {deleted}")
            w(f"kept_changed_since: {kept}")
            w(f"invoices_unlinked: {unlinked}")
            return

        plan = plan_backfill()
        w("APPLY" if apply else "DRY RUN — nothing written (use --apply to write)")
        for key in COUNTERS:
            w(f"{key}: {plan.report.get(key, 0)}")
        if not apply:
            w(f"would_create: {len(plan.rows)}")
        else:
            created, linked = apply_plan(plan, link_invoices=link_invoices)
            w(f"created: {created}")
            w(f"invoices_linked: {linked}" + ("" if link_invoices else " (use --link-invoices to link)"))

        if plan.rows:
            w("")
            w("التفاصيل (الحالة | رقم الملف | الموعد | الحجز | السبب):")
            for p in plan.rows[:details]:
                w(f"  {p.status} | {p.file_number} | {p.scheduled_at:%Y-%m-%d %H:%M} | {p.booking_code or '-'} | {p.reason}")
            if len(plan.rows) > details:
                w(f"  … و {len(plan.rows) - details} أخرى")
        if plan.linkable:
            w("")
            w("فواتير يمكن ربطها (رقم الفاتورة | رقم الملف):")
            for _id, number, file_number, _ref in plan.linkable[:details]:
                w(f"  #{number} | {file_number}")
