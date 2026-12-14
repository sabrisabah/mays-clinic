from django.core.management.base import BaseCommand

from clinic.visits import auto_mark_no_shows


class Command(BaseCommand):
    help = ("Mark confirmed visits past their grace period as no-show. Does nothing "
            "unless BookingSettings.auto_no_show_enabled is on (off by default).")

    def handle(self, *args, **options):
        marked = auto_mark_no_shows()
        self.stdout.write(f"marked {marked} visit(s) as no-show")
