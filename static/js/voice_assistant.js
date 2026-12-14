(function () {
    const panel = document.getElementById('voiceAssistant');
    if (!panel) return;

    const live = document.getElementById('assistantAnnouncement');
    const confirmPanel = document.getElementById('takenConfirmation');
    const confirmText = document.getElementById('takenConfirmationText');
    const doses = [...document.querySelectorAll('.assistant-dose')];
    const language = panel.dataset.language || 'off';
    let selectedDose = null;
    let recognition = null;

    function fill(template, values) {
        return Object.entries(values).reduce((text, [key, value]) => text.replaceAll(`{${key}}`, value || ''), template || '');
    }

    function doseSentence(dose) {
        const time = dose.dataset.doseTime;
        const instruction = language === 'ml' ? `${dose.dataset.doseInstruction}, ${time}` : `${dose.dataset.doseInstruction}, at ${time}`;
        return fill(panel.dataset.readTemplate, {
            medicine: dose.dataset.doseName,
            dosage: dose.dataset.doseDosage,
            instruction,
        });
    }

    async function announce(text, speak = true) {
        live.textContent = text;
        if (!speak || !('speechSynthesis' in window)) return;
        let selectedVoice = null;
        if (language === 'ml') {
            await new Promise(resolve => {
                let done = false;
                const finish = () => {
                    if (done) return;
                    selectedVoice = speechSynthesis.getVoices().find(item => item.lang?.toLowerCase().startsWith('ml')) || null;
                    if (selectedVoice) { done = true; speechSynthesis.removeEventListener('voiceschanged', finish); clearTimeout(timeout); resolve(); }
                };
                const timeout = setTimeout(() => {
                    if (!done) { done = true; speechSynthesis.removeEventListener('voiceschanged', finish); selectedVoice = speechSynthesis.getVoices().find(item => item.lang?.toLowerCase().startsWith('ml')) || null; resolve(); }
                }, 1500);
                speechSynthesis.addEventListener('voiceschanged', finish);
                speechSynthesis.getVoices();
            });
            if (!selectedVoice) {
                const message = 'Malayalam voice is not installed. Add a Malayalam text-to-speech voice in your device accessibility or text-to-speech settings, then reload this page.';
                live.textContent = message;
                const notice = new SpeechSynthesisUtterance(message);
                notice.lang = 'en-IN';
                speechSynthesis.speak(notice);
                return;
            }
        }
        const utterance = new SpeechSynthesisUtterance(text);
        utterance.lang = language === 'ml' ? 'ml-IN' : 'en-IN';
        if (selectedVoice) utterance.voice = selectedVoice;
        window.speechSynthesis.cancel();
        window.speechSynthesis.speak(utterance);
    }

    function nextDose() {
        return selectedDose || doses[0] || null;
    }

    function commandNext() {
        const currentIndex = selectedDose ? doses.indexOf(selectedDose) : -1;
        const dose = doses[(currentIndex + 1) % doses.length];
        if (!dose) return announce('There are no pending medicines today.');
        selectedDose = dose;
        dose.focus?.();
        dose.scrollIntoView({ block: 'nearest' });
        announce(doseSentence(dose));
    }

    function commandRead() {
        if (!doses.length) return announce('There are no pending medicines today.');
        doses.forEach((dose, index) => setTimeout(() => {
            announce(doseSentence(dose));
        }, index * 4500));
    }

    function commandTaken() {
        const dose = nextDose();
        if (!dose) return announce('There are no pending medicines today.');
        selectedDose = dose;
        const ask = language === 'ml'
            ? `${dose.dataset.doseName} എടുത്തതായി രേഖപ്പെടുത്തണോ? അതെ അല്ലെങ്കിൽ ഇല്ല എന്ന് പറയുക.`
            : `Mark ${dose.dataset.doseName} as taken? Say yes or no.`;
        confirmText.textContent = ask;
        confirmPanel.hidden = false;
        announce(ask);
        confirmPanel.querySelector('#confirmTaken').focus();
    }

    function submitAction(action) {
        const dose = nextDose();
        if (!dose) return announce('There are no pending medicines today.');
        const form = dose.querySelector(action === 'taken' ? '[data-taken-form]' : action === 'skipped' ? '[data-skip-form]' : '[data-snooze-form]');
        if (form) form.requestSubmit();
    }

    function processCommand(raw) {
        const text = raw.toLocaleLowerCase().trim().replace(/[.!?,]/g, '');
        if (!text) return;
        if (!confirmPanel.hidden) {
            if (/^(yes|yeah|confirm|അതെ|ശരി)$/.test(text)) {
                const dose = selectedDose;
                confirmPanel.hidden = true;
                announce(language === 'ml' ? `${dose.dataset.doseName} കഴിച്ചതായി രേഖപ്പെടുത്തി.` : `${dose.dataset.doseName} marked as taken.`, false);
                return submitAction('taken');
            }
            if (/^(no|nope|cancel|ഇല്ല|വേണ്ട)$/.test(text)) {
                confirmPanel.hidden = true;
                selectedDose = null;
                return announce(language === 'ml' ? 'റദ്ദാക്കി.' : 'Cancelled.');
            }
            return announce(language === 'ml' ? 'അതെ അല്ലെങ്കിൽ ഇല്ല എന്ന് പറയുക.' : 'Please say yes or no.');
        }

        if (/^(next medicine|next|അടുത്ത മരുന്ന്|അടുത്തത്)$/.test(text)) return commandNext();
        if (/^(read today.?s medicines|read medicines|ഇന്നത്തെ മരുന്നുകൾ വായിക്കുക|ഇന്നത്തെ മരുന്നുകൾ)$/.test(text)) return commandRead();
        if (/^(mark taken|taken|മരുന്ന് എടുത്തു|എടുത്തു)$/.test(text)) return commandTaken();
        if (/^(snooze|snooze medicine|മാറ്റിവയ്ക്കുക|സ്നൂസ്)$/.test(text)) return submitAction('snooze');
        if (/^(skipped|skip|mark skipped|ഒഴിവാക്കുക|മരുന്ന് ഒഴിവാക്കി)$/.test(text)) return submitAction('skipped');
        if (/^(help|shortcuts|സഹായം|സഹായിക്കൂ)$/.test(text)) return announce(panel.dataset.help);
        announce(language === 'ml' ? 'ആ കമാൻഡ് മനസ്സിലായില്ല. സഹായം ചോദിക്കുക.' : 'I did not understand that command. Say help or use the shortcut list.', false);
    }

    document.querySelectorAll('[data-command]').forEach(button => button.addEventListener('click', () => {
        const actions = { next: commandNext, read: commandRead, taken: commandTaken, skipped: () => submitAction('skipped'), snooze: () => submitAction('snooze'), help: () => announce(panel.dataset.help) };
        actions[button.dataset.command]?.();
    }));

    document.querySelectorAll('[data-dose-action]').forEach(button => button.addEventListener('click', () => {
        selectedDose = button.closest('.assistant-dose');
        if (button.dataset.doseAction === 'taken') commandTaken();
        else submitAction(button.dataset.doseAction);
    }));

    document.getElementById('confirmTaken').addEventListener('click', () => {
        if (!selectedDose) return;
        confirmPanel.hidden = true;
        announce(language === 'ml' ? 'സ്ഥിരീകരിക്കുന്നു.' : 'Confirming the medicine is marked as taken.', false);
        submitAction('taken');
    });
    document.getElementById('cancelTaken').addEventListener('click', () => {
        confirmPanel.hidden = true;
        selectedDose = null;
        announce(language === 'ml' ? 'റദ്ദാക്കി.' : 'Cancelled.');
    });

    document.addEventListener('keydown', event => {
        if (event.altKey || event.ctrlKey || event.metaKey || /INPUT|TEXTAREA|SELECT/.test(event.target.tagName)) return;
        const key = event.key.toLowerCase();
        if (!confirmPanel.hidden) {
            if (key === 'y') document.getElementById('confirmTaken').click();
            if (key === 'n' || key === 'escape') document.getElementById('cancelTaken').click();
            return;
        }
        const shortcuts = { n: commandNext, r: commandRead, t: commandTaken, s: () => submitAction('skipped'), z: () => submitAction('snooze'), h: () => announce(panel.dataset.help) };
        if (shortcuts[key]) { event.preventDefault(); shortcuts[key](); }
    });

    const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    const support = document.getElementById('recognitionSupport');
    if (!Recognition) {
        support.textContent = 'Speech recognition is not supported here. Use the buttons or keyboard shortcuts below.';
    } else {
        recognition = new Recognition();
        recognition.lang = language === 'ml' ? 'ml-IN' : 'en-IN';
        recognition.continuous = true;
        recognition.interimResults = false;
        recognition.onresult = event => processCommand(event.results[event.results.length - 1][0].transcript);
        recognition.onerror = event => announce(`Speech recognition error: ${event.error}. Use the buttons or keyboard shortcuts.`, false);
        document.getElementById('startRecognition').addEventListener('click', () => {
            try { recognition.start(); support.textContent = 'Listening. Chrome needs microphone permission and an internet connection.'; }
            catch (_) { support.textContent = 'Speech recognition is already listening.'; }
        });
    }

    const flash = document.querySelector('main .alert-success, main .alert-warning, main .alert-info');
    const flashMatch = flash?.textContent.match(/(?:Marked|Snoozed)\s+(.+?)(?:\s+as\s+(TAKEN|SKIPPED)|\s+for\s+10 minutes)/i);
    if (flashMatch) {
        const action = /Snoozed/i.test(flash.textContent) ? 'snoozed' : flashMatch[2]?.toLowerCase() === 'skipped' ? 'skipped' : 'taken';
        announce(fill(panel.dataset[`${action}Template`], { medicine: flashMatch[1] }));
    } else announce(panel.dataset.ready, true);
})();
