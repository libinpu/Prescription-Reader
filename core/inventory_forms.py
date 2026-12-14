import uuid
from datetime import date
from decimal import Decimal

from django import forms

from core.models import InventoryBatch, InventoryTransaction


class MedicineStockAddForm(forms.Form):
    quantity = forms.DecimalField(
        max_digits=12, decimal_places=3, min_value=Decimal('0.001'),
        widget=forms.NumberInput(attrs={'class': 'form-control', 'step': '0.001', 'min': '0.001'}),
    )
    unit = forms.ChoiceField(
        choices=[('', 'Choose a unit')] + InventoryBatch.UNIT_CHOICES,
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    expiry_date = forms.DateField(
        required=False, widget=forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
    )
    reason = forms.CharField(
        required=False, max_length=240,
        widget=forms.TextInput(attrs={'class': 'form-control', 'maxlength': 240}),
    )
    creation_key = forms.UUIDField(widget=forms.HiddenInput())

    def __init__(self, *args, **kwargs):
        initial = kwargs.setdefault('initial', {})
        initial.setdefault('creation_key', uuid.uuid4())
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        expiry = cleaned.get('expiry_date')
        if expiry and expiry < date.today():
            self.add_error('expiry_date', 'Expiry date cannot be in the past.')
        return cleaned


class MedicineStockCorrectForm(forms.Form):
    batch_id = forms.ChoiceField(widget=forms.Select(attrs={'class': 'form-select'}))
    quantity = forms.DecimalField(
        max_digits=12, decimal_places=3, min_value=Decimal('0'),
        widget=forms.NumberInput(attrs={'class': 'form-control', 'step': '0.001', 'min': '0'}),
    )
    reason = forms.CharField(
        max_length=240, widget=forms.TextInput(attrs={'class': 'form-control', 'maxlength': 240}),
    )
    idempotency_key = forms.UUIDField(widget=forms.HiddenInput())

    def __init__(self, *args, batches=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['batch_id'].choices = [
            (batch.pk, f'{batch.get_unit_display()} · expires {batch.expiry_date or "not recorded"}')
            for batch in batches
        ]
        self.fields['idempotency_key'].initial = uuid.uuid4()


class InventoryBatchCreateForm(forms.ModelForm):
    initial_quantity = forms.DecimalField(
        max_digits=12,
        decimal_places=3,
        min_value=Decimal('0'),
        label='Quantity purchased',
        widget=forms.NumberInput(attrs={'class': 'form-control', 'step': '0.001', 'min': '0'}),
    )
    creation_key = forms.UUIDField(widget=forms.HiddenInput())
    prescription_id = forms.IntegerField(required=False, widget=forms.HiddenInput())
    expiry_date = forms.DateField(
        widget=forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
    )

    class Meta:
        model = InventoryBatch
        fields = [
            'medicine_name',
            'generic_name',
            'batch_number',
            'medicine_form',
            'unit',
            'purchase_date',
            'expiry_date',
            'low_stock_threshold',
            'notes',
        ]
        widgets = {
            'medicine_name': forms.TextInput(attrs={'class': 'form-control', 'maxlength': 150}),
            'generic_name': forms.TextInput(attrs={'class': 'form-control', 'maxlength': 150}),
            'batch_number': forms.TextInput(attrs={'class': 'form-control', 'maxlength': 80}),
            'medicine_form': forms.Select(attrs={'class': 'form-select'}),
            'unit': forms.Select(attrs={'class': 'form-select'}),
            'purchase_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'expiry_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'low_stock_threshold': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.001', 'min': '0'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['creation_key'].initial = uuid.uuid4()
        self.fields['purchase_date'].initial = date.today()
        self.fields['low_stock_threshold'].initial = Decimal('5')

    def clean(self):
        cleaned = super().clean()
        purchase_date = cleaned.get('purchase_date')
        expiry_date = cleaned.get('expiry_date')
        threshold = cleaned.get('low_stock_threshold')
        if purchase_date and purchase_date > date.today():
            self.add_error('purchase_date', 'Purchase date cannot be in the future.')
        if purchase_date and expiry_date and expiry_date < purchase_date:
            self.add_error('expiry_date', 'Expiry date cannot be earlier than purchase date.')
        if threshold is not None and threshold < 0:
            self.add_error('low_stock_threshold', 'Low-stock threshold cannot be negative.')
        return cleaned


class InventoryBatchEditForm(forms.ModelForm):
    expiry_date = forms.DateField(
        widget=forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
    )

    class Meta:
        model = InventoryBatch
        fields = [
            'medicine_name',
            'generic_name',
            'batch_number',
            'medicine_form',
            'unit',
            'purchase_date',
            'expiry_date',
            'low_stock_threshold',
            'notes',
        ]
        widgets = {
            'medicine_name': forms.TextInput(attrs={'class': 'form-control', 'maxlength': 150}),
            'generic_name': forms.TextInput(attrs={'class': 'form-control', 'maxlength': 150}),
            'batch_number': forms.TextInput(attrs={'class': 'form-control', 'maxlength': 80}),
            'medicine_form': forms.Select(attrs={'class': 'form-select'}),
            'unit': forms.Select(attrs={'class': 'form-select'}),
            'purchase_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'expiry_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'low_stock_threshold': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.001', 'min': '0'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk and self.instance.transactions.exists():
            self.fields['unit'].disabled = True
            self.fields['unit'].help_text = 'Unit is fixed after stock transactions are recorded.'

    def clean(self):
        cleaned = super().clean()
        purchase_date = cleaned.get('purchase_date')
        expiry_date = cleaned.get('expiry_date')
        threshold = cleaned.get('low_stock_threshold')
        if purchase_date and purchase_date > date.today():
            self.add_error('purchase_date', 'Purchase date cannot be in the future.')
        if purchase_date and expiry_date and expiry_date < purchase_date:
            self.add_error('expiry_date', 'Expiry date cannot be earlier than purchase date.')
        if threshold is not None and threshold < 0:
            self.add_error('low_stock_threshold', 'Low-stock threshold cannot be negative.')
        return cleaned


class InventoryTransactionForm(forms.Form):
    transaction_type = forms.ChoiceField(
        choices=InventoryTransaction.TYPE_CHOICES,
        widget=forms.Select(attrs={'class': 'form-select'}),
    )
    quantity = forms.DecimalField(
        max_digits=12,
        decimal_places=3,
        min_value=Decimal('0.001'),
        widget=forms.NumberInput(attrs={'class': 'form-control', 'step': '0.001', 'min': '0.001'}),
    )
    reason = forms.CharField(
        required=False,
        max_length=240,
        widget=forms.TextInput(attrs={'class': 'form-control', 'maxlength': 240}),
    )
    idempotency_key = forms.UUIDField(widget=forms.HiddenInput())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['idempotency_key'].initial = uuid.uuid4()
