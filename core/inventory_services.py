from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import F, Q, Sum
from django.utils import timezone

from core.models import InventoryAlert, InventoryBatch, InventoryTransaction


class StockChangeError(ValueError):
    pass


def _quantity_text(quantity):
    return f'{quantity:f}'.rstrip('0').rstrip('.') or '0'


def _batch_alert_messages(batch, today):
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

    if not expired and batch.current_quantity <= batch.low_stock_threshold:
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
        )
    )
    desired = {}
    for batch in batches:
        for alert_type, message in _batch_alert_messages(batch, today).items():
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


def create_inventory_batch(user, cleaned_data, creation_key, prescription=None):
    initial_quantity = cleaned_data.pop('initial_quantity')
    defaults = {
        **cleaned_data,
        'prescription': prescription,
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
                reason='Initial stock',
            )
    return batch, created


def apply_stock_transaction(
    user,
    batch_id,
    transaction_type,
    quantity,
    idempotency_key,
    reason='',
    today=None,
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
        if expiry_unknown and transaction_type in {'purchase', 'usage', 'adjustment_in'}:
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
