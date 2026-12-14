from django.core.management.base import BaseCommand

from core.models import ReminderNotificationLog
from core.twilio_service import TwilioDeliveryError, fetch_message_status
from core.time_utils import india_now_naive


class Command(BaseCommand):
    help = 'Refresh delivery status for recent SMS messages with Twilio SIDs.'

    def handle(self, *args, **options):
        count = 0
        logs = ReminderNotificationLog.objects.filter(channel='sms').exclude(twilio_message_sid='').order_by('-attempted_at')[:100]
        for log in logs:
            try:
                result = fetch_message_status(log.twilio_message_sid)
            except TwilioDeliveryError as exc:
                log.error_code, log.error_message = exc.code[:30], str(exc)[:255]
            else:
                status = result.status.lower()
                log.provider_status, log.error_code = status[:30], result.error_code[:30]
                log.status = 'delivered' if status == 'delivered' else 'failed' if status in {'failed', 'undelivered', 'canceled'} else 'sent' if status in {'queued', 'accepted', 'sending', 'sent'} else 'unknown'
                log.error_message = 'Twilio reported that this message was not delivered.' if log.status == 'failed' else ''
            log.updated_at = india_now_naive()
            log.save(update_fields=['provider_status', 'error_code', 'error_message', 'status', 'updated_at'])
            count += 1
        self.stdout.write(self.style.SUCCESS(f'Refreshed {count} SMS statuses.'))
