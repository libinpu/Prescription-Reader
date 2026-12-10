from datetime import date, timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import F, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.inventory_forms import (
    InventoryBatchCreateForm,
    InventoryBatchEditForm,
    InventoryTransactionForm,
)
from core.inventory_services import (
    StockChangeError,
    apply_stock_transaction,
    batch_expiry_status,
    create_inventory_batch,
    inventory_summary,
    refresh_inventory_alerts,
)
from core.models import InventoryAlert, InventoryBatch, Prescription


@login_required
def inventory_index(request):
    today = date.today()
    alerts = refresh_inventory_alerts(request.user, today)
    summary = inventory_summary(request.user, today)
    search = request.GET.get('q', '').strip()[:100]
    status = request.GET.get('status', '').strip()
    batches = InventoryBatch.objects.filter(
        user=request.user,
        is_archived=(status == 'archived'),
    )
    if search:
        batches = batches.filter(
            Q(medicine_name__icontains=search)
            | Q(generic_name__icontains=search)
            | Q(batch_number__icontains=search)
        )

    if status == 'available':
        batches = batches.filter(current_quantity__gt=0, expiry_date__gte=today)
    elif status == 'low_stock':
        batches = batches.filter(current_quantity__lte=F('low_stock_threshold')).filter(
            Q(expiry_date__isnull=True) | Q(expiry_date__gte=today)
        )
    elif status == 'expiring_7':
        batches = batches.filter(
            current_quantity__gt=0,
            expiry_date__gte=today,
            expiry_date__lte=today + timedelta(days=7),
        )
    elif status == 'expiring_30':
        batches = batches.filter(
            current_quantity__gt=0,
            expiry_date__gte=today,
            expiry_date__lte=today + timedelta(days=30),
        )
    elif status == 'expired':
        batches = batches.filter(current_quantity__gt=0, expiry_date__lt=today)
    elif status == 'valid':
        batches = batches.filter(expiry_date__gt=today + timedelta(days=30))
    elif status == 'expiry_unknown':
        batches = batches.filter(expiry_date__isnull=True)
    page_obj = Paginator(batches.select_related('prescription'), 25).get_page(request.GET.get('page'))
    rows = []
    for batch in page_obj.object_list:
        expiry_status = batch_expiry_status(batch, today)
        rows.append({
            'batch': batch,
            'expiry_status': expiry_status,
            'low_stock': expiry_status != 'expired' and batch.current_quantity <= batch.low_stock_threshold,
            'can_use': (
                not batch.is_archived
                and batch.current_quantity > 0
                and expiry_status in {'valid', 'expiring_7', 'expiring_30'}
            ),
        })

    return render(request, 'inventory/index.html', {
        **summary,
        'alerts': alerts,
        'rows': rows,
        'page_obj': page_obj,
        'search': search,
        'status': status,
    })


@login_required
def inventory_add(request):
    prescription_id = request.POST.get('prescription_id') if request.method == 'POST' else request.GET.get('prescription_id')
    prescription = None
    if prescription_id:
        if not prescription_id.isdigit():
            return render(request, 'inventory/form.html', {
                'form': InventoryBatchCreateForm(),
                'is_create': True,
            }, status=400)
        prescription = get_object_or_404(Prescription, id=prescription_id, user=request.user)

    initial = {
        'medicine_name': request.GET.get('medicine_name', '').strip()[:150],
        'purchase_date': date.today(),
        'prescription_id': prescription.id if prescription else None,
    }
    form = InventoryBatchCreateForm(request.POST or None, initial=initial)
    if request.method == 'POST' and form.is_valid():
        cleaned_data = {
            field_name: form.cleaned_data[field_name]
            for field_name in InventoryBatchCreateForm.Meta.fields
        }
        cleaned_data['initial_quantity'] = form.cleaned_data['initial_quantity']
        batch, created = create_inventory_batch(
            request.user,
            cleaned_data,
            form.cleaned_data['creation_key'],
            prescription,
        )
        if created:
            messages.success(request, f'{batch.medicine_name} stock batch added.')
        else:
            messages.info(request, 'This inventory form was already submitted.')
        return redirect('inventory_detail', batch_id=batch.id)

    return render(request, 'inventory/form.html', {
        'form': form,
        'is_create': True,
        'prescription': prescription,
    })


@login_required
def inventory_edit(request, batch_id):
    batch = get_object_or_404(
        InventoryBatch,
        id=batch_id,
        user=request.user,
        is_archived=False,
    )
    form = InventoryBatchEditForm(request.POST or None, instance=batch)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, f'{batch.medicine_name} details updated.')
        return redirect('inventory_detail', batch_id=batch.id)

    return render(request, 'inventory/form.html', {
        'form': form,
        'is_create': False,
        'batch': batch,
    })


@login_required
def inventory_detail(request, batch_id):
    batch = get_object_or_404(InventoryBatch, id=batch_id, user=request.user)
    form = InventoryTransactionForm(request.POST or None)
    if request.method == 'POST':
        if batch.is_archived:
            messages.error(request, 'Archived stock batches cannot be changed.')
            return redirect('inventory_detail', batch_id=batch.id)
        if form.is_valid():
            try:
                updated_batch, created = apply_stock_transaction(
                    request.user,
                    batch.id,
                    form.cleaned_data['transaction_type'],
                    form.cleaned_data['quantity'],
                    form.cleaned_data['idempotency_key'],
                    form.cleaned_data['reason'],
                )
            except StockChangeError as exc:
                form.add_error(None, str(exc))
            else:
                if created:
                    messages.success(
                        request,
                        f'{updated_batch.medicine_name} stock updated to '
                        f'{updated_batch.current_quantity} {updated_batch.get_unit_display()}.',
                    )
                else:
                    messages.info(request, 'This stock change was already recorded.')
                return redirect('inventory_detail', batch_id=batch.id)

    alerts = refresh_inventory_alerts(request.user)
    transactions = batch.transactions.order_by('-created_at', '-id')[:100]
    return render(request, 'inventory/detail.html', {
        'batch': batch,
        'form': form,
        'alerts': alerts,
        'transactions': transactions,
        'expiry_status': batch_expiry_status(batch),
        'low_stock': (
            batch_expiry_status(batch) != 'expired'
            and batch.current_quantity <= batch.low_stock_threshold
        ),
        'can_use': (
            not batch.is_archived
            and batch.current_quantity > 0
            and batch_expiry_status(batch) in {'valid', 'expiring_7', 'expiring_30'}
        ),
    }, status=400 if request.method == 'POST' and form.errors else 200)


@login_required
@require_POST
def inventory_delete(request, batch_id):
    batch = get_object_or_404(
        InventoryBatch,
        id=batch_id,
        user=request.user,
        is_archived=False,
    )
    batch.is_archived = True
    batch.save(update_fields=['is_archived', 'updated_at'])
    InventoryAlert.objects.filter(batch=batch, is_active=True).update(
        is_active=False,
        updated_at=timezone.now(),
    )
    messages.info(request, f'{batch.medicine_name} batch archived; its transaction history was retained.')
    return redirect('inventory_index')
