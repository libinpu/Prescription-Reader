import json
from dataclasses import dataclass

from django.conf import settings

class TwilioDeliveryError(Exception):
    def __init__(self, message, code='', retryable=False, unknown=False):
        super().__init__(message)
        self.code = str(code or '')
        self.retryable = retryable
        self.unknown = unknown


@dataclass(frozen=True)
class TwilioMessageResult:
    sid: str
    status: str
    error_code: str = ''


@dataclass(frozen=True)
class TwilioVerificationResult:
    sid: str
    status: str
    error_code: str = ''


def _sender(channel):
    if channel == 'sms':
        return settings.TWILIO_PHONE_NUMBER
    return settings.TWILIO_WHATSAPP_NUMBER


def _address(channel, phone_number):
    if channel != 'whatsapp':
        return phone_number
    if phone_number.startswith('whatsapp:'):
        return phone_number
    return f'whatsapp:{phone_number}'


def _safe_twilio_error(error):
    code = getattr(error, 'code', '') or ''
    status = getattr(error, 'status', None)
    provider_message = str(getattr(error, 'msg', '') or '').lower()
    if 'balance' in provider_message or 'fund' in provider_message:
        message = 'The Twilio account may have insufficient balance; check its billing status.'
    elif str(code) == '20003':
        message = 'Twilio authentication or account authorization failed.'
    elif status in (401, 403):
        message = 'Twilio rejected this request because of account permissions or billing status.'
    elif str(code) == '21608':
        message = 'This Twilio trial account can message only verified recipient numbers.'
    elif str(code) == '21610':
        message = 'The recipient opted out of SMS reminders.'
    elif str(code) == '21211':
        message = 'Twilio rejected the recipient number as invalid.'
    elif str(code) == '21614':
        message = 'The recipient number is not a valid SMS-capable number.'
    elif str(code) == '63016':
        message = 'WhatsApp requires an approved template for this notification.'
    elif str(code) == '63007':
        message = 'The configured WhatsApp sender is not available in this Twilio account.'
    elif str(code) == '30007':
        message = 'The carrier filtered this message.'
    elif str(code) in {'60200', '60203', '60212'}:
        message = 'Twilio Verify rejected the request or reached a verification rate limit.'
    else:
        message = f'Twilio rejected this request (error {code or "unknown"}).'

    retryable = status == 429 or str(code) == '20429'
    unknown = (status is None and not retryable) or (
        status >= 500 if isinstance(status, int) else False
    )
    return TwilioDeliveryError(
        message,
        code=code,
        retryable=retryable,
        unknown=unknown,
    )


def send_message(channel, phone_number, body, content_variables=None):
    account_sid = settings.TWILIO_ACCOUNT_SID
    auth_token = settings.TWILIO_AUTH_TOKEN
    messaging_service_sid = (
        settings.TWILIO_MESSAGING_SERVICE_SID if channel == 'sms' else ''
    )
    sender = '' if messaging_service_sid else _sender(channel)
    if not account_sid or not auth_token or (not messaging_service_sid and not sender):
        raise TwilioDeliveryError(
            'Twilio credentials or sender number are not configured.',
            code='configuration',
        )

    kwargs = {
        'body': body,
        'to': _address(channel, phone_number),
    }
    if messaging_service_sid:
        kwargs['messaging_service_sid'] = messaging_service_sid
    else:
        kwargs['from_'] = _address(channel, sender)
    if channel == 'whatsapp' and settings.TWILIO_WHATSAPP_CONTENT_SID:
        kwargs['content_sid'] = settings.TWILIO_WHATSAPP_CONTENT_SID
        kwargs['content_variables'] = json.dumps(content_variables or {}, ensure_ascii=False)
        kwargs.pop('body')
    if settings.TWILIO_STATUS_CALLBACK_URL:
        kwargs['status_callback'] = settings.TWILIO_STATUS_CALLBACK_URL

    from twilio.base.exceptions import TwilioException, TwilioRestException
    from twilio.rest import Client

    try:
        message = Client(account_sid, auth_token).messages.create(**kwargs)
    except TwilioRestException as exc:
        raise _safe_twilio_error(exc) from exc
    except TwilioException as exc:
        raise TwilioDeliveryError(
            'Twilio did not confirm the message outcome; automatic retry was stopped to avoid duplicates.',
            code='transport',
            unknown=True,
        ) from exc

    return TwilioMessageResult(
        sid=message.sid,
        status=message.status or 'unknown',
        error_code=str(getattr(message, 'error_code', '') or ''),
    )


def fetch_message_status(message_sid):
    if not settings.TWILIO_ACCOUNT_SID or not settings.TWILIO_AUTH_TOKEN:
        raise TwilioDeliveryError('Twilio credentials are not configured.', code='configuration')
    from twilio.base.exceptions import TwilioException, TwilioRestException
    from twilio.rest import Client
    try:
        message = Client(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN).messages(message_sid).fetch()
    except TwilioRestException as exc:
        raise _safe_twilio_error(exc) from exc
    except TwilioException as exc:
        raise TwilioDeliveryError('Twilio could not confirm delivery status.', code='transport', unknown=True) from exc
    return TwilioMessageResult(sid=message.sid, status=message.status or 'unknown', error_code=str(getattr(message, 'error_code', '') or ''))


def _verify_service():
    account_sid = settings.TWILIO_ACCOUNT_SID
    auth_token = settings.TWILIO_AUTH_TOKEN
    service_sid = settings.TWILIO_VERIFY_SERVICE_SID
    if not account_sid or not auth_token or not service_sid:
        raise TwilioDeliveryError(
            'Twilio Verify credentials or service are not configured.',
            code='configuration',
        )

    from twilio.rest import Client

    return Client(account_sid, auth_token).verify.v2.services(service_sid)


def start_phone_verification(phone_number):
    from twilio.base.exceptions import TwilioException, TwilioRestException

    try:
        verification = _verify_service().verifications.create(
            to=phone_number,
            channel='sms',
        )
    except TwilioRestException as exc:
        raise _safe_twilio_error(exc) from exc
    except TwilioException as exc:
        raise TwilioDeliveryError(
            'Twilio Verify did not confirm the request outcome; wait before requesting another code.',
            code='transport',
            unknown=True,
        ) from exc

    return TwilioVerificationResult(
        sid=verification.sid,
        status=verification.status or 'unknown',
        error_code=str(getattr(verification, 'error_code', '') or ''),
    )


def check_phone_verification(phone_number, code):
    from twilio.base.exceptions import TwilioException, TwilioRestException

    try:
        verification = _verify_service().verification_checks.create(
            to=phone_number,
            code=code,
        )
    except TwilioRestException as exc:
        raise _safe_twilio_error(exc) from exc
    except TwilioException as exc:
        raise TwilioDeliveryError(
            'Twilio Verify could not confirm the code. Please try again.',
            code='transport',
            unknown=True,
        ) from exc

    return TwilioVerificationResult(
        sid=verification.sid,
        status=verification.status or 'unknown',
        error_code=str(getattr(verification, 'error_code', '') or ''),
    )


def validate_twilio_signature(url, params, signature):
    if not settings.TWILIO_AUTH_TOKEN or not signature:
        return False
    from twilio.request_validator import RequestValidator

    return RequestValidator(settings.TWILIO_AUTH_TOKEN).validate(url, params, signature)
