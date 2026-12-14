(function () {
    const panel = document.getElementById('voiceAssistant');
    if (!panel) return;

    const live = document.getElementById('assistantAnnouncement');
    const heard = document.getElementById('recognisedSpeech');
    const languageDisplay = document.getElementById('recognitionLanguage');
    const confirmPanel = document.getElementById('takenConfirmation');
    const confirmText = document.getElementById('takenConfirmationText');
    const doses = [...document.querySelectorAll('.assistant-dose')];
    const phrases = JSON.parse(document.getElementById('voiceCommandPhrases').textContent);
    const navigationUrls = JSON.parse(document.getElementById('voiceNavigationUrls').textContent);
    const allPageLabels = JSON.parse(document.getElementById('voiceNavigationLabels').textContent);
    const confirmationRequired = JSON.parse(document.getElementById('voiceConfirmationRequired').textContent);
    let language = panel.dataset.language === 'ml' ? 'ml' : 'en';
    let selectedDose = null;
    let pendingAction = null;
    let recognition = null;
    let listening = false;

    function normalize(text) {
        return (text || '').normalize('NFKC').toLocaleLowerCase().trim()
            .replace(/[\p{P}\p{S}]/gu, ' ').replace(/\s+/g, ' ').trim();
    }

    function matchCommand(text) {
        const phrase = normalize(text);
        const matches = Object.entries(phrases)
            .filter(([, aliases]) => aliases.some(alias => normalize(alias) === phrase))
            .map(([command]) => command);
        if (matches.length === 1) return matches[0];
        if (matches.length > 1) return null;
        const safeMatches = Object.entries(phrases)
            .filter(([command, aliases]) => (command === 'help' || command.startsWith('page_')) &&
                aliases.some(alias => (` ${phrase} `).includes(` ${normalize(alias)} `)))
            .map(([command]) => command);
        const unique = [...new Set([...matches, ...safeMatches])];
        return unique.length === 1 ? unique[0] : null;
    }

    function fill(template, values) {
        return Object.entries(values).reduce((text, [key, value]) => (text || '').replaceAll(`{${key}}`, value || ''), template || '');
    }

    function getVoice(lang) {
        return new Promise(resolve => {
            let done = false;
            const find = () => {
                const prefix = lang === 'ml' ? 'ml' : 'en';
                const voice = speechSynthesis.getVoices().find(item => item.lang && item.lang.toLowerCase().startsWith(prefix));
                if (voice && !done) {
                    done = true;
                    speechSynthesis.removeEventListener('voiceschanged', find);
                    clearTimeout(timer);
                    resolve(voice);
                }
            };
            const timer = setTimeout(() => {
                if (done) return;
                done = true;
                speechSynthesis.removeEventListener('voiceschanged', find);
                resolve(speechSynthesis.getVoices().find(item => item.lang && item.lang.toLowerCase().startsWith(lang === 'ml' ? 'ml' : 'en')) || null);
            }, 1500);
            speechSynthesis.addEventListener('voiceschanged', find);
            speechSynthesis.getVoices();
        });
    }

    async function announce(text, { speak = true, after = null } = {}) {
        live.textContent = text;
        if (!speak || !('speechSynthesis' in window)) { if (after) after(); return; }
        let voice = await getVoice(language);
        let spokenText = text;
        let spokenLang = language;
        if (language === 'ml' && !voice) {
            spokenText = 'Malayalam voice is not available. Install a Malayalam text-to-speech voice in your device accessibility or text-to-speech settings, then reload this page.';
            live.textContent = spokenText;
            voice = await getVoice('en');
            spokenLang = 'en';
        }
        const utterance = new SpeechSynthesisUtterance(spokenText);
        utterance.lang = spokenLang === 'ml' ? 'ml-IN' : 'en-IN';
        if (voice) utterance.voice = voice;
        utterance.onend = () => { if (after) after(); };
        window.speechSynthesis.cancel();
        window.speechSynthesis.speak(utterance);
        if (after) setTimeout(after, 5000);
    }

    function doseSentence(dose) {
        const instruction = language === 'ml'
            ? `${dose.dataset.doseInstruction}, ${dose.dataset.doseTime}`
            : `${dose.dataset.doseInstruction}, at ${dose.dataset.doseTime}`;
        return fill(panel.dataset.readTemplate, {
            medicine: dose.dataset.doseName,
            dosage: dose.dataset.doseDosage,
            instruction,
        });
    }

    function nextDose() {
        return selectedDose || doses[0] || null;
    }

    function commandNext() {
        if (!doses.length) return announce(language === 'ml' ? 'ഇന്ന് മരുന്നുകൾ ബാക്കിയില്ല.' : 'There are no pending medicines today.');
        const index = selectedDose ? doses.indexOf(selectedDose) : -1;
        selectedDose = doses[(index + 1) % doses.length];
        selectedDose.focus();
        selectedDose.scrollIntoView({ block: 'nearest' });
        announce(doseSentence(selectedDose));
    }

    function commandRead() {
        if (!doses.length) return announce(language === 'ml' ? 'ഇന്ന് മരുന്നുകൾ ബാക്കിയില്ല.' : 'There are no pending medicines today.');
        doses.forEach((dose, index) => setTimeout(() => announce(doseSentence(dose)), index * 5000));
    }

    function askForConfirmation(action) {
        const dose = nextDose();
        if (!dose) return announce(language === 'ml' ? 'ഇന്ന് മരുന്നുകൾ ബാക്കിയില്ല.' : 'There are no pending medicines today.');
        selectedDose = dose;
        pendingAction = action;
        confirmText.textContent = fill(panel.dataset[`confirm${action === 'taken' ? 'Taken' : 'Skipped'}`], { medicine: dose.dataset.doseName });
        confirmPanel.hidden = false;
        announce(confirmText.textContent);
        document.getElementById('confirmTaken').focus();
    }

    function submitAction(action) {
        const dose = nextDose();
        if (!dose) return announce(language === 'ml' ? 'ഇന്ന് മരുന്നുകൾ ബാക്കിയില്ല.' : 'There are no pending medicines today.');
        const form = dose.querySelector(action === 'taken' ? '[data-taken-form]' : action === 'skipped' ? '[data-skip-form]' : '[data-snooze-form]');
        if (form) form.requestSubmit();
    }

    function navigate(command) {
        if (command === 'go_back') {
            const backText = language === 'ml' ? panel.dataset.backMl : panel.dataset.backEn;
            return announce(backText, { after: () => window.history.back() });
        }
        const url = navigationUrls[command];
        const page = allPageLabels[language][command];
        if (!url || !page) return sayNotUnderstood();
        announce(fill(panel.dataset.openingTemplate, { page }), { after: () => window.location.assign(url) });
    }

    function sayNotUnderstood() {
        announce(panel.dataset.notUnderstood);
    }

    function processCommand(rawText, alternatives = [rawText]) {
        const normalized = normalize(rawText);
        const readings = alternatives.map(matchCommand).filter(Boolean);
        const distinct = [...new Set(readings)];
        const command = distinct.length === 1 ? distinct[0] : null;
        const alternativesText = alternatives.map(text => `“${text}”`).join('; ');
        heard.textContent = `Heard: “${rawText}”. Normalised: “${normalized}”. Alternatives: ${alternativesText}.${command ? ` Matched: ${command}.` : ' Not matched.'}`;
        if (!command) return sayNotUnderstood();

        if (pendingAction) {
            if (command === 'yes') return acceptConfirmation();
            if (command === 'no') return cancelConfirmation();
            return sayNotUnderstood();
        }
        if (command === 'yes' || command === 'no') return sayNotUnderstood();
        if (confirmationRequired.includes(command)) return askForConfirmation(command);
        if (command.startsWith('page_') || command === 'go_back') return navigate(command);
        if (command === 'next') return commandNext();
        if (command === 'read') return commandRead();
        if (command === 'snooze') return submitAction('snooze');
        if (command === 'help') return announce(panel.dataset.help);
        return sayNotUnderstood();
    }

    function acceptConfirmation() {
        if (!pendingAction || !selectedDose) return sayNotUnderstood();
        const action = pendingAction;
        const template = panel.dataset[`${action}Template`];
        const confirmation = fill(template, { medicine: selectedDose.dataset.doseName });
        confirmPanel.hidden = true;
        pendingAction = null;
        announce(confirmation, { speak: false });
        submitAction(action);
    }

    function cancelConfirmation() {
        pendingAction = null;
        confirmPanel.hidden = true;
        announce(language === 'ml' ? 'റദ്ദാക്കി.' : 'Cancelled.');
    }

    document.querySelectorAll('[data-command]').forEach(button => button.addEventListener('click', () => {
        const actions = { next: commandNext, read: commandRead, taken: () => askForConfirmation('taken'), skipped: () => askForConfirmation('skipped'), snooze: () => submitAction('snooze'), help: () => announce(panel.dataset.help) };
        actions[button.dataset.command]?.();
    }));

    document.querySelectorAll('[data-dose-action]').forEach(button => button.addEventListener('click', () => {
        selectedDose = button.closest('.assistant-dose');
        if (button.dataset.doseAction === 'taken' || button.dataset.doseAction === 'skipped') askForConfirmation(button.dataset.doseAction);
        else submitAction(button.dataset.doseAction);
    }));

    document.getElementById('confirmTaken').addEventListener('click', acceptConfirmation);
    document.getElementById('cancelTaken').addEventListener('click', cancelConfirmation);

    function switchLanguage() {
        language = language === 'ml' ? 'en' : 'ml';
        if (recognition) {
            const resume = listening;
            if (resume) recognition.stop();
            recognition.lang = language === 'ml' ? 'ml-IN' : 'en-IN';
            languageDisplay.textContent = recognition.lang;
            if (resume) setTimeout(() => { try { recognition.start(); } catch (_) {} }, 100);
        }
        announce(language === 'ml' ? 'ഭാഷ മലയാളത്തിലേക്ക് മാറ്റി.' : 'Command language switched to English.');
    }

    document.getElementById('switchRecognitionLanguage').addEventListener('click', switchLanguage);
    document.addEventListener('keydown', event => {
        if (event.altKey || event.ctrlKey || event.metaKey || /INPUT|TEXTAREA|SELECT/.test(event.target.tagName)) return;
        const key = event.key.toLowerCase();
        if (!confirmPanel.hidden) {
            if (key === 'y') acceptConfirmation();
            if (key === 'x' || key === 'escape') cancelConfirmation();
            return;
        }
        const shortcuts = { n: commandNext, r: commandRead, t: () => askForConfirmation('taken'), s: () => askForConfirmation('skipped'), z: () => submitAction('snooze'), h: () => announce(panel.dataset.help), g: switchLanguage };
        if (shortcuts[key]) { event.preventDefault(); shortcuts[key](); }
    });

    const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    const support = document.getElementById('recognitionSupport');
    const startButton = document.getElementById('startRecognition');
    if (!Recognition) {
        support.textContent = language === 'ml' ? 'സംസാര തിരിച്ചറിയൽ ലഭ്യമല്ല. ബട്ടണുകളും കീബോർഡ് കുറുക്കുവഴികളും ഉപയോഗിക്കുക.' : 'Speech recognition is not supported here. Use the buttons or keyboard shortcuts below.';
    } else {
        recognition = new Recognition();
        recognition.lang = language === 'ml' ? 'ml-IN' : 'en-IN';
        recognition.maxAlternatives = 5;
        languageDisplay.textContent = recognition.lang;
        recognition.continuous = true;
        recognition.interimResults = false;
        recognition.onresult = event => {
            const result = event.results[event.results.length - 1];
            const alternatives = Array.from({ length: Math.min(result.length, 5) }, (_, index) => result[index].transcript);
            processCommand(alternatives[0] || '', alternatives);
        };
        recognition.onerror = () => sayNotUnderstood();
        recognition.onend = () => {
            if (listening) setTimeout(() => { try { recognition.start(); } catch (_) {} }, 150);
            else startButton.textContent = language === 'ml' ? 'ശബ്ദ കമാൻഡുകൾ തുടങ്ങുക' : 'Start voice commands';
        };
        startButton.addEventListener('click', () => {
            listening = !listening;
            if (listening) {
                recognition.lang = language === 'ml' ? 'ml-IN' : 'en-IN';
                languageDisplay.textContent = recognition.lang;
                try { recognition.start(); } catch (_) {}
                startButton.textContent = language === 'ml' ? 'നിർത്തുക' : 'Stop listening';
                support.textContent = language === 'ml' ? 'കേൾക്കുന്നു. മൈക്രോഫോൺ അനുമതി ആവശ്യമാണ്.' : 'Listening. Chrome needs microphone permission and an internet connection.';
            } else recognition.stop();
        });
    }

    const flash = document.querySelector('main .alert-success, main .alert-warning, main .alert-info');
    const flashText = flash?.textContent || '';
    const flashMatch = flashText.match(/(?:Marked|Snoozed)\s+(.+?)(?:\s+as\s+(TAKEN|SKIPPED)|\s+for\s+10 minutes)/i);
    if (flashMatch) {
        const action = /Snoozed/i.test(flashText) ? 'snoozed' : flashMatch[2]?.toLowerCase() || 'taken';
        announce(fill(panel.dataset[`${action}Template`], { medicine: flashMatch[1] }));
    } else announce(panel.dataset.ready);
})();
