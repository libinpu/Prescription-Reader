import re

from django import forms

from core.models import Medicine, MedicineReminder


WEEKDAY_CHOICES = (
    ('0', 'Monday'),
    ('1', 'Tuesday'),
    ('2', 'Wednesday'),
    ('3', 'Thursday'),
    ('4', 'Friday'),
    ('5', 'Saturday'),
    ('6', 'Sunday'),
)


class MedicineReminderForm(forms.ModelForm):
    weekdays = forms.MultipleChoiceField(
        choices=WEEKDAY_CHOICES,
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )

    class Meta:
        model = MedicineReminder
        fields = (
            'medicine',
            'medicine_name',
            'dosage',
            'reminder_time',
            'start_date',
            'end_date',
            'frequency',
            'weekdays',
            'instructions',
            'notification_type',
        )
        widgets = {
            'medicine': forms.Select(attrs={'class': 'form-select'}),
            'medicine_name': forms.TextInput(attrs={'class': 'form-control', 'maxlength': 150}),
            'dosage': forms.TextInput(attrs={'class': 'form-control', 'maxlength': 80}),
            'reminder_time': forms.TimeInput(attrs={'class': 'form-control', 'type': 'time'}),
            'start_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'end_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'frequency': forms.Select(attrs={'class': 'form-select'}),
            'instructions': forms.Select(attrs={'class': 'form-select'}),
            'notification_type': forms.Select(attrs={'class': 'form-select'}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['medicine'].required = False
        self.fields['medicine'].label = 'Linked medicine (optional)'
        self.fields['medicine'].help_text = (
            'Link this reminder to a medicine so pausing or archiving that medicine stops SMS.'
        )
        self.fields['medicine'].queryset = (
            Medicine.objects.filter(user=user).order_by('medicine_name')
            if user is not None
            else Medicine.objects.none()
        )
        if self.instance and self.instance.pk:
            self.initial['weekdays'] = [str(day) for day in self.instance.weekdays]
        self.fields['medicine_name'].widget.attrs['required'] = True
        self.fields['dosage'].widget.attrs['required'] = True

    def clean(self):
        cleaned_data = super().clean()
        start_date = cleaned_data.get('start_date')
        end_date = cleaned_data.get('end_date')
        frequency = cleaned_data.get('frequency')
        weekdays = cleaned_data.get('weekdays') or []

        if start_date and end_date and end_date < start_date:
            self.add_error('end_date', 'End date cannot be earlier than start date.')
        if frequency == 'weekdays' and not weekdays:
            self.add_error('weekdays', 'Select at least one weekday.')
        if frequency == 'daily':
            cleaned_data['weekdays'] = []
        else:
            cleaned_data['weekdays'] = [int(day) for day in weekdays]
        return cleaned_data

    def save(self, commit=True):
        reminder = super().save(commit=False)
        reminder.weekdays = self.cleaned_data['weekdays']
        if commit:
            reminder.save()
            self.save_m2m()
        return reminder


class PhoneNumberForm(forms.Form):
    phone_number = forms.CharField(
        max_length=16,
        widget=forms.TextInput(
            attrs={
                'class': 'form-control',
                'placeholder': '+919876543210',
                'autocomplete': 'tel',
            }
        ),
    )

    def clean_phone_number(self):
        phone_number = re.sub(r'[\s().-]', '', self.cleaned_data['phone_number'])
        if not re.fullmatch(r'\+[1-9]\d{7,14}', phone_number):
            raise forms.ValidationError(
                'Enter a valid international number, for example +919876543210.'
            )
        return phone_number


class VerificationCodeForm(forms.Form):
    code = forms.RegexField(
        regex=r'^\d{6}$',
        error_messages={'invalid': 'Enter the six-digit verification code.'},
        widget=forms.TextInput(
            attrs={
                'class': 'form-control',
                'inputmode': 'numeric',
                'autocomplete': 'one-time-code',
                'maxlength': 6,
            }
        ),
    )


class NotificationConsentForm(forms.Form):
    sms_enabled = forms.BooleanField(
        required=False,
        widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}),
    )
    whatsapp_enabled = forms.BooleanField(
        required=False,
        widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}),
    )
    include_medicine_name_in_sms = forms.BooleanField(required=False, widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}))
