from django.core.management.base import BaseCommand

from core.scheduler import process_due_reminders


class Command(BaseCommand):
    help = 'Mark overdue doses unacknowledged and notify caregivers with user consent.'

    def handle(self, *_args, **_options):
        summary = process_due_reminders()
        self.stdout.write(
            'Date: {date}; checked: {doses_checked}; reminder timestamps set: '
            '{reminder_timestamps_set}; marked unacknowledged: {marked_unacknowledged}; '
            'caregiver notifications created: {caregiver_notifications_created}'.format(
                **summary
            )
        )
