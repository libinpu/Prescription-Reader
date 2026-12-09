from core.models import Notification
from core.translations import TRANSLATIONS


def inject_globals(request):
    lang = 'ml'
    if request.user.is_authenticated:
        lang = request.user.language or 'ml'
    elif 'lang' in request.session:
        lang = request.session['lang']

    if lang not in TRANSLATIONS:
        lang = 'en'

    unread_count = 0
    if request.user.is_authenticated:
        unread_count = Notification.objects.filter(recipient=request.user, is_read=False).count()

    return {
        't': TRANSLATIONS[lang],
        'current_lang': lang,
        'unread_notifications_count': unread_count,
    }
