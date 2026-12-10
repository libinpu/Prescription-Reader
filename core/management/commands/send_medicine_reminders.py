from django.core.management.base import BaseCommand, CommandError

from core.reminder_services import process_due_reminders


class Command(BaseCommand):
    help = 'Send due SMS and WhatsApp medicine reminders through Twilio.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='List due occurrences without contacting Twilio or creating notification logs.',
        )

    def handle(self, *_args, **options):
        if _args:
            raise CommandError('This command does not accept positional arguments.')
        summary = process_due_reminders(dry_run=options['dry_run'])
        self.stdout.write(
            'Due: {due}; accepted by Twilio: {sent}; simulated: {simulated}; skipped: {skipped}; '
            'failed: {failed}; unknown: {unknown}; duplicate: {duplicate}; dry-run: {dry_run}'.format(
                **summary
            )
        )
        if summary['failed'] or summary['unknown']:
            self.stderr.write(self.style.WARNING(
                'Some notification attempts failed or have an unknown delivery outcome; '
                'see the user-scoped reminder history.'
            ))
