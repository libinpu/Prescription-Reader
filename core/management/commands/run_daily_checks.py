from django.core.management.base import BaseCommand

from core.inventory_alert_services import run_daily_inventory_checks


class Command(BaseCommand):
    help = 'Send daily low-stock and medicine-expiry SMS alerts.'

    def handle(self, *args, **options):
        summary = run_daily_inventory_checks()
        self.stdout.write(
            'Low-stock medicines: {low_stock}; expiring medicines: {expiry}; '
            'sent: {sent}; simulated: {simulated}; skipped: {skipped}; '
            'duplicates: {duplicate}; failed: {failed}; unknown: {unknown}'.format(**summary)
        )
