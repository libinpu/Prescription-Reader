from datetime import date, timedelta
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from django.db import transaction
from django.db.models import F, Q, Sum
from django.utils import timezone

from core.models import InventoryAlert, InventoryBatch, InventoryTransaction
from core.time_utils import india_today


class StockChangeError(ValueError):
    pass


def _quantity_text(quantity):
    return f'{quantity:f}'.rstrip('0').rstrip('.') or '0'


def medicine_stock_days_left(medicine, today=None):
    today = today or date.today()
    dose_count = medicine.schedules.filter(reminder_enabled=True).count()
    units_per_dose = medicine.units_per_dose
    if not units_per_dose or units_per_dose <= 0 or dose_count == 0:
        return None

    batches = InventoryBatch.objects.filter(
        user_id=medicine.user_id,
        medicine_id=medicine.id,
        is_archived=False,
        current_quantity__gt=0,
    ).filter(Q(expiry_date__isnull=True) | Q(expiry_date__gte=today))
    units = list(batches.values_list('unit', flat=True).distinct())
    if len(units) > 1:
        return None
    total = batches.aggregate(total=Sum('current_quantity'))['total'] or Decimal('0')
    return total / (units_per_dose * dose_count)


def _batch_alert_messages(batch, today, medicine_days_left=None):
    messages = {}
    if batch.is_archived:
        return messages

    expired = batch.expiry_date is not None and batch.expiry_date < today
    has_stock = batch.current_quantity > 0

    if has_stock and batch.expiry_date:
        days_until_expiry = (batch.expiry_date - today).days
        if expired:
            messages['expired'] = f'{batch.medicine_name} has expired. Do not use this stock.'
        elif days_until_expiry <= 7:
            messages['expiring_7'] = f'{batch.medicine_name} expires within 7 days.'
        elif days_until_expiry <= 30:
            messages['expiring_30'] = f'{batch.medicine_name} expires within 30 days.'

    if not expired and (
        batch.current_quantity <= batch.low_stock_threshold
        or (medicine_days_left is not None and medicine_days_left < 3)
    ):
        if medicine_days_left is not None and medicine_days_left < 3:
            messages['low_stock'] = (
                f'{batch.medicine_name}: stock estimate is under 3 days '
                f'({_quantity_text(batch.current_quantity)} {batch.get_unit_display()} in this batch).'
            )
        else:
            messages['low_stock'] = (
                f'{batch.medicine_name}: {_quantity_text(batch.current_quantity)} {batch.get_unit_display()} '
                f'remaining (threshold {_quantity_text(batch.low_stock_threshold)}).'
            )
    return messages


def refresh_inventory_alerts(user, today=None):
    today = today or date.today()
    batches = list(
        InventoryBatch.objects.filter(user=user)
        .only(
            'id',
            'medicine_name',
            'unit',
            'current_quantity',
            'low_stock_threshold',
            'expiry_date',
            'is_archived',
            'medicine_id',
        )
    )
    days_left_by_medicine = {}
    medicine_ids = {batch.medicine_id for batch in batches if batch.medicine_id}
    if medicine_ids:
        from core.models import Medicine

        for medicine in Medicine.objects.filter(id__in=medicine_ids, user=user).prefetch_related('schedules'):
            days_left_by_medicine[medicine.id] = medicine_stock_days_left(medicine, today)
    desired = {}
    for batch in batches:
        for alert_type, message in _batch_alert_messages(
            batch, today, days_left_by_medicine.get(batch.medicine_id)
        ).items():
            desired[(batch.id, alert_type)] = message

    existing_alerts = list(
        InventoryAlert.objects.filter(batch__user=user).select_related('batch')
    )
    existing = {(alert.batch_id, alert.alert_type): alert for alert in existing_alerts}
    to_create = []
    to_update = []
    now = timezone.now()

    for key, message in desired.items():
        alert = existing.get(key)
        if alert is None:
            batch_id, alert_type = key
            to_create.append(
                InventoryAlert(batch_id=batch_id, alert_type=alert_type, message=message)
            )
        elif not alert.is_active or alert.message != message:
            alert.is_active = True
            alert.message = message
            alert.updated_at = now
            to_update.append(alert)

    for key, alert in existing.items():
        if alert.is_active and key not in desired:
            alert.is_active = False
            alert.updated_at = now
            to_update.append(alert)

    if to_create:
        InventoryAlert.objects.bulk_create(to_create, ignore_conflicts=True)
    if to_update:
        InventoryAlert.objects.bulk_update(to_update, ['is_active', 'message', 'updated_at'])

    return (
        InventoryAlert.objects.filter(batch__user=user, is_active=True)
        .select_related('batch')
        .order_by('alert_type', 'batch__medicine_name')[:8]
    )


def inventory_summary(user, today=None):
    today = today or date.today()
    batches = InventoryBatch.objects.filter(user=user, is_archived=False)
    non_expired = Q(expiry_date__isnull=True) | Q(expiry_date__gte=today)
    usable = batches.filter(current_quantity__gt=0, expiry_date__gte=today)

    unit_labels = dict(InventoryBatch.UNIT_CHOICES)
    stock_by_unit = [
        {
            'unit': row['unit'],
            'label': unit_labels.get(row['unit'], row['unit']),
            'quantity': row['total'],
        }
        for row in usable.values('unit').annotate(total=Sum('current_quantity')).order_by('unit')
    ]

    return {
        'inventory_total_medicines': batches.values('medicine_name').distinct().count(),
        'inventory_available_batches': usable.count(),
        'inventory_stock_by_unit': stock_by_unit,
        'inventory_low_stock_count': (
            batches.filter(current_quantity__lte=F('low_stock_threshold'))
            .filter(non_expired)
            .count()
        ),
        'inventory_expiring_soon_count': batches.filter(
            current_quantity__gt=0,
            expiry_date__gte=today,
            expiry_date__lte=today + timedelta(days=30),
        ).count(),
        'inventory_expired_count': batches.filter(
            current_quantity__gt=0,
            expiry_date__lt=today,
        ).count(),
    }


def batch_expiry_status(batch, today=None):
    today = today or date.today()
    if batch.expiry_date is None:
        return 'unknown'
    if batch.expiry_date < today:
        return 'expired'
    days_until_expiry = (batch.expiry_date - today).days
    if days_until_expiry <= 7:
        return 'expiring_7'
    if days_until_expiry <= 30:
        return 'expiring_30'
    return 'valid'


def create_inventory_batch(
    user, cleaned_data, creation_key, prescription=None, medicine=None, reason='Initial stock'
):
    initial_quantity = cleaned_data.pop('initial_quantity')
    defaults = {
        **cleaned_data,
        'prescription': prescription,
        'medicine': medicine,
        'quantity_purchased': initial_quantity,
        'current_quantity': initial_quantity,
    }
    with transaction.atomic():
        batch, created = InventoryBatch.objects.get_or_create(
            user=user,
            creation_key=creation_key,
            defaults=defaults,
        )
        if created and initial_quantity > 0:
            InventoryTransaction.objects.create(
                batch=batch,
                transaction_type='purchase',
                quantity=initial_quantity,
                quantity_before=Decimal('0'),
                quantity_after=initial_quantity,
                reason=reason,
            )
    return batch, created


def set_batch_quantity(user, medicine, batch_id, quantity, reason, idempotency_key, today=None):
    today = today or date.today()
    quantity = Decimal(quantity)
    reason = (reason or '').strip()
    if quantity < 0:
        raise StockChangeError('Quantity cannot be negative.')
    if not reason:
        raise StockChangeError('Enter a reason for correcting stock.')

    with transaction.atomic():
        batch = InventoryBatch.objects.select_for_update().get(
            id=batch_id, user=user, medicine=medicine, is_archived=False,
        )
        previous = InventoryTransaction.objects.filter(
            batch=batch, idempotency_key=idempotency_key,
        ).first()
        if previous:
            if previous.quantity_after == quantity and previous.reason == reason:
                return batch, False
            raise StockChangeError('This correction form was already submitted with different values.')
        if batch.expiry_date and batch.expiry_date < today:
            raise StockChangeError('Expired stock cannot be corrected. Archive it and add a new batch.')

        before = batch.current_quantity
        if quantity == before:
            return batch, False
        transaction_type = 'adjustment_in' if quantity > before else 'adjustment_out'
        delta = abs(quantity - before)
        batch.current_quantity = quantity
        batch.save(update_fields=['current_quantity', 'updated_at'])
        InventoryTransaction.objects.create(
            batch=batch,
            transaction_type=transaction_type,
            quantity=delta,
            quantity_before=before,
            quantity_after=quantity,
            reason=reason,
            idempotency_key=idempotency_key,
        )
    return batch, True


def apply_stock_transaction(
    user,
    batch_id,
    transaction_type,
    quantity,
    idempotency_key,
    reason='',
    today=None,
    allow_unknown_expiry=False,
):
    today = today or date.today()
    quantity = Decimal(quantity)
    if quantity <= 0:
        raise StockChangeError('Quantity must be greater than zero.')

    with transaction.atomic():
        batch = InventoryBatch.objects.select_for_update().get(
            id=batch_id,
            user=user,
            is_archived=False,
        )
        previous = InventoryTransaction.objects.filter(
            batch=batch,
            idempotency_key=idempotency_key,
        ).first()
        if previous:
            same_submission = (
                previous.transaction_type == transaction_type
                and previous.quantity == quantity
                and previous.reason == reason
            )
            if same_submission:
                return batch, False
            raise StockChangeError('This stock-change form was already submitted with different values.')

        valid_types = {choice[0] for choice in InventoryTransaction.TYPE_CHOICES}
        if transaction_type not in valid_types:
            raise StockChangeError('Choose a valid stock transaction.')

        expired = batch.expiry_date is not None and batch.expiry_date < today
        expiry_unknown = batch.expiry_date is None
        if expiry_unknown and not allow_unknown_expiry and transaction_type in {'purchase', 'usage', 'adjustment_in'}:
            raise StockChangeError('Record a valid expiry date before using or increasing this batch.')
        if expired and transaction_type in {'purchase', 'usage', 'adjustment_in'}:
            raise StockChangeError('Expired stock cannot be used or increased. Create a new batch for new stock.')

        before = batch.current_quantity
        if transaction_type in {'purchase', 'adjustment_in'}:
            after = before + quantity
        else:
            after = before - quantity
        if after < 0:
            raise StockChangeError('The transaction would make available stock negative.')

        batch.current_quantity = after
        update_fields = ['current_quantity', 'updated_at']
        if transaction_type == 'purchase':
            batch.quantity_purchased += quantity
            update_fields.append('quantity_purchased')
        batch.save(update_fields=update_fields)
        InventoryTransaction.objects.create(
            batch=batch,
            transaction_type=transaction_type,
            quantity=quantity,
            quantity_before=before,
            quantity_after=after,
            reason=reason,
            idempotency_key=idempotency_key,
        )
    return batch, True


def deduct_stock_for_dose(dose):
    medicine = dose.medicine
    units_per_dose = medicine.units_per_dose
    if not units_per_dose or units_per_dose <= 0:
        return 'Stock was not deducted because units per dose are not set.'

    today = india_today()
    batches = list(
        InventoryBatch.objects.select_for_update().filter(
            user_id=dose.user_id,
            medicine_id=medicine.id,
            is_archived=False,
            current_quantity__gt=0,
        ).filter(Q(expiry_date__isnull=True) | Q(expiry_date__gte=today))
        .order_by(F('expiry_date').asc(nulls_last=True), 'id')
    )
    if not batches:
        return 'Stock was not deducted because no usable stock is linked to this medicine.'
    if len({batch.unit for batch in batches}) != 1:
        return 'Stock was not deducted because linked stock uses different units.'

    remaining = Decimal(units_per_dose)
    available = sum((batch.current_quantity for batch in batches), Decimal('0'))
    if available < remaining:
        return 'Stock was not deducted because there is not enough usable stock for one dose.'

    cycle_reason = f'dose:{dose.id}:taken:{dose.response_time.isoformat()}'
    for batch in batches:
        if remaining <= 0:
            break
        quantity = min(batch.current_quantity, remaining)
        apply_stock_transaction(
            dose.user,
            batch.id,
            'usage',
            quantity,
            uuid5(NAMESPACE_URL, f'{cycle_reason}:batch:{batch.id}'),
            reason=cycle_reason,
            today=today,
            allow_unknown_expiry=True,
        )
        remaining -= quantity
    return None


def restore_stock_for_dose(dose, cycle_reason):
    with transaction.atomic():
        usage_transactions = list(
            InventoryTransaction.objects.select_related('batch').filter(
                batch__user_id=dose.user_id,
                batch__medicine_id=dose.medicine_id,
                transaction_type='usage',
                reason=cycle_reason,
            ).order_by('id')
        )
        for usage in usage_transactions:
            batch = InventoryBatch.objects.select_for_update().get(
                id=usage.batch_id,
                user_id=dose.user_id,
            )
            restore_key = uuid5(NAMESPACE_URL, f'dose-stock-restore:{usage.id}')
            if InventoryTransaction.objects.filter(batch=batch, idempotency_key=restore_key).exists():
                continue
            before = batch.current_quantity
            after = before + usage.quantity
            batch.current_quantity = after
            batch.save(update_fields=['current_quantity', 'updated_at'])
            InventoryTransaction.objects.create(
                batch=batch,
                transaction_type='adjustment_in',
                quantity=usage.quantity,
                quantity_before=before,
                quantity_after=after,
                reason=f'Restored stock for dose {dose.id}.',
                idempotency_key=restore_key,
            )
