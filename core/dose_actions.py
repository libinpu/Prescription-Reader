from datetime import timedelta

from django.db import transaction

from core.models import DoseRecord, UserSettings
from core.inventory_services import deduct_stock_for_dose, restore_stock_for_dose
from core.scheduler import notify_caregivers
from core.time_utils import format_time_ampm, india_now_naive


class DoseActionError(ValueError):
    pass


def confirm_dose_action(user_id, dose_id, action):
    if action not in {'taken', 'not_taken'}:
        raise DoseActionError('Invalid confirmation action.')

    with transaction.atomic():
        dose = (
            DoseRecord.objects.select_for_update()
            .select_related('medicine', 'user')
            .get(id=dose_id, user_id=user_id)
        )
        if dose.status in {'taken', 'not_taken'}:
            return dose, False
        if dose.status not in {'pending', 'missed', 'unacknowledged'}:
            raise DoseActionError('This dose cannot be confirmed in its current state.')
        if not dose.medicine.is_active or dose.medicine.is_archived:
            raise DoseActionError('Restore or activate this medicine before confirming a dose.')

        dose.status = action
        dose.response_time = india_now_naive()
        dose.save(update_fields=['status', 'response_time'])

        if action == 'taken':
            dose.stock_warning = deduct_stock_for_dose(dose)

        user_settings = UserSettings.objects.filter(user_id=user_id).first()
        if action == 'taken':
            if user_settings and user_settings.notify_caregiver_on_taken:
                notify_caregivers(
                    elder_id=user_id,
                    medicine_id=dose.medicine_id,
                    dose_record_id=dose.id,
                    notification_type='dose_taken',
                    message=(
                        f'{dose.user.name} took {dose.medicine.medicine_name} '
                        f'({dose.medicine.dosage}) scheduled at {format_time_ampm(dose.scheduled_time)}.'
                    ),
                )
        elif not user_settings or user_settings.notify_caregiver_on_not_taken:
            notify_caregivers(
                elder_id=user_id,
                medicine_id=dose.medicine_id,
                dose_record_id=dose.id,
                notification_type='dose_not_taken',
                message=(
                    f'{dose.user.name} skipped {dose.medicine.medicine_name} '
                    f'({dose.medicine.dosage}) at {format_time_ampm(dose.scheduled_time)}.'
                ),
            )

    return dose, True


def undo_taken_dose(user_id, dose_id):
    with transaction.atomic():
        dose = (
            DoseRecord.objects.select_for_update()
            .select_related('medicine')
            .filter(id=dose_id, user_id=user_id, status='taken')
            .first()
        )
        if dose is None:
            return None, False

        if dose.response_time:
            cycle_reason = f'dose:{dose.id}:taken:{dose.response_time.isoformat()}'
            restore_stock_for_dose(dose, cycle_reason)

        dose.status = 'pending'
        dose.response_time = None
        dose.save(update_fields=['status', 'response_time'])

    return dose, True


def snooze_dose(user_id, dose_id):
    with transaction.atomic():
        dose = (
            DoseRecord.objects.select_for_update()
            .select_related('medicine')
            .get(id=dose_id, user_id=user_id)
        )
        if dose.status != 'pending':
            raise DoseActionError('Only pending doses can be snoozed.')
        if not dose.medicine.is_active or dose.medicine.is_archived:
            raise DoseActionError('Restore or activate this medicine before snoozing a dose.')

        dose.snoozed_until = india_now_naive() + timedelta(minutes=10)
        dose.save(update_fields=['snoozed_until'])

    return dose
