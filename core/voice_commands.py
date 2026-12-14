import re
import unicodedata


# Aliases are matched as complete, normalized phrases. Add variants here so the
# browser and the tests use the same command vocabulary.
VOICE_COMMAND_PHRASES = {
    'taken': ['taken', 'mark taken', 'kazhichu', 'kazhichu poyi', 'കഴിച്ചു'],
    'skipped': ['skipped', 'skip', 'kazhichilla', 'kazhikkilla', 'കഴിച്ചില്ല'],
    'snooze': ['snooze', 'pinne', 'kurachu kazhinju', 'പിന്നെ'],
    'next': ['next medicine', 'next', 'adutha marunnu', 'അടുത്ത മരുന്ന്'],
    'read': ["read today's medicines", 'read today medicines', 'innathe marunnu', 'ഇന്നത്തെ മരുന്ന്'],
    'help': ['help', 'sahayam', 'സഹായം'],
    'yes': ['yes', 'yeah', 'athe', 'ശരി'],
    'no': ['no', 'nope', 'alla', 'വേണ്ട'],
    'go_back': ['go back', 'back', 'തിരികെ പോകുക'],
    'page_dashboard': ['dashboard', 'home', 'വീട്'],
    'page_medicines': ['medicines', 'medicine list', 'marunnu', 'marunnukal', 'മരുന്ന്', 'മരുന്നുകൾ'],
    'page_reminders': ['reminders', 'ormappeduthal', 'ഓർമ്മപ്പെടുത്തൽ'],
    'page_history': ['history', 'charithram', 'ചരിത്രം'],
    'page_stock': ['stock', 'inventory', 'സ്റ്റോക്ക്'],
    'page_caregivers': ['caregivers', 'paricharakar', 'പരിചാരകർ'],
    'page_sms': ['sms reminders', 'sms', 'എസ്എംഎസ് ഓർമ്മപ്പെടുത്തൽ'],
    'page_settings': ['settings', 'kramikaranam', 'ക്രമീകരണം'],
    'page_upload': ['upload prescription', 'prescription upload', 'കുറിപ്പടി അപ്‌ലോഡ് ചെയ്യുക'],
    'page_check_medicine': ['check my medicine', 'medicine check', 'marunnu parishodhikkuka', 'മരുന്ന് പരിശോധിക്കുക'],
}

VOICE_NAVIGATION_ROUTES = {
    'page_dashboard': 'dashboard',
    'page_medicines': 'medicines_index',
    'page_reminders': 'reminders_index',
    'page_history': 'history_index',
    'page_stock': 'inventory_index',
    'page_caregivers': 'caregivers_index',
    'page_sms': 'automatic_reminders',
    'page_settings': 'settings',
    'page_upload': 'prescription_upload',
    'page_check_medicine': 'check_medicine',
}

VOICE_NAVIGATION_LABELS = {
    'en': {
        'page_dashboard': 'dashboard', 'page_medicines': 'medicines',
        'page_reminders': 'reminders', 'page_history': 'history',
        'page_stock': 'stock', 'page_caregivers': 'caregivers',
        'page_sms': 'SMS reminders', 'page_settings': 'settings',
        'page_upload': 'prescription upload', 'page_check_medicine': 'medicine check',
    },
    'ml': {
        'page_dashboard': 'ഡാഷ്ബോർഡ്', 'page_medicines': 'മരുന്നുകൾ',
        'page_reminders': 'ഓർമ്മപ്പെടുത്തലുകൾ', 'page_history': 'ചരിത്രം',
        'page_stock': 'സ്റ്റോക്ക്', 'page_caregivers': 'പരിചാരകർ',
        'page_sms': 'എസ്എംഎസ് ഓർമ്മപ്പെടുത്തലുകൾ', 'page_settings': 'ക്രമീകരണങ്ങൾ',
        'page_upload': 'കുറിപ്പടി അപ്‌ലോഡ്', 'page_check_medicine': 'മരുന്ന് പരിശോധന',
    },
}

VOICE_CONFIRMATION_REQUIRED = ('taken', 'skipped')


def normalize_voice_phrase(text):
    text = unicodedata.normalize('NFKC', text or '').casefold().strip()
    text = ''.join(' ' if unicodedata.category(char).startswith('P') else char for char in text)
    return re.sub(r'\s+', ' ', text).strip()


def match_voice_command(text, phrase_table=None, allow_safe_partial=True):
    normalized = normalize_voice_phrase(text)
    if not normalized:
        return None
    table = phrase_table or VOICE_COMMAND_PHRASES
    matches = {
        command
        for command, phrases in table.items()
        if any(normalize_voice_phrase(phrase) == normalized for phrase in phrases)
    }
    if len(matches) == 1:
        return next(iter(matches))
    if matches:
        return None
    if allow_safe_partial:
        padded = f' {normalized} '
        matches.update(
            command
            for command, aliases in table.items()
            if command == 'help' or command.startswith('page_')
            if any(f' {normalize_voice_phrase(alias)} ' in padded for alias in aliases)
        )
    return next(iter(matches)) if len(matches) == 1 else None


def match_voice_alternatives(alternatives, phrase_table=None):
    """Return one unambiguous command across the browser's recognition alternatives."""
    matches = {
        command
        for text in alternatives
        if (command := match_voice_command(text, phrase_table=phrase_table)) is not None
    }
    return next(iter(matches)) if len(matches) == 1 else None
