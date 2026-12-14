(function () {
    const shownDoseIds = new Set();
    const submittedDoseForms = new WeakSet();

    document.addEventListener('submit', function (event) {
        const form = event.target;
        if (!(form instanceof HTMLFormElement)) return;
        const actionPath = new URL(form.action, window.location.href).pathname;
        if (!/^\/reminders\/(confirm|snooze)\/\d+\/$/.test(actionPath)) return;
        if (submittedDoseForms.has(form)) {
            event.preventDefault();
            return;
        }
        submittedDoseForms.add(form);
    }, true);

    function announceText(text) {
        const target = document.getElementById('voiceLiveStatus') || document.getElementById('assistantAnnouncement');
        if (target) target.textContent = text;
    }

    function waitForVoice(language) {
        if (!('speechSynthesis' in window)) return Promise.resolve(null);
        return new Promise(resolve => {
            let settled = false;
            const finish = () => {
                if (settled) return;
                const prefix = language === 'ml' ? 'ml' : 'en';
                const voice = window.speechSynthesis.getVoices().find(item => item.lang && item.lang.toLowerCase().startsWith(prefix));
                if (voice || language !== 'ml') {
                    settled = true;
                    window.speechSynthesis.removeEventListener('voiceschanged', finish);
                    clearTimeout(timeout);
                    resolve(voice || null);
                }
            };
            const timeout = setTimeout(() => {
                settled = true;
                window.speechSynthesis.removeEventListener('voiceschanged', finish);
                const prefix = language === 'ml' ? 'ml' : 'en';
                resolve(window.speechSynthesis.getVoices().find(item => item.lang && item.lang.toLowerCase().startsWith(prefix)) || null);
            }, 1600);
            window.speechSynthesis.addEventListener('voiceschanged', finish);
            window.speechSynthesis.getVoices();
        });
    }

    function fillVoiceTemplate(template, values) {
        return Object.entries(values).reduce((text, [key, value]) => text.replaceAll(`{${key}}`, value || ''), template || '');
    }

    async function speakEnglishFallback(message) {
        if (!('speechSynthesis' in window)) return;
        const voice = await waitForVoice('en');
        const utterance = new SpeechSynthesisUtterance(message);
        utterance.lang = 'en-IN';
        if (voice) utterance.voice = voice;
        window.speechSynthesis.speak(utterance);
    }

    async function speakReminder(medicineName, dosage, lang, instruction = '') {
        const config = document.getElementById('live-reminder-container');
        const selected = config?.dataset.voiceLanguage || 'off';
        if (selected === 'off' || !('speechSynthesis' in window) || !window.sessionStorage.getItem('voice-enabled')) return;
        const voice = await waitForVoice(selected);
        if (selected === 'ml' && !voice) {
            const message = config.dataset.voiceNoMl || 'Malayalam voice is not available. Install a Malayalam text-to-speech voice in device accessibility or text-to-speech settings, then reload this page.';
            announceText(message);
            speakEnglishFallback(message);
            return;
        }
        const template = config.dataset.voiceReadTemplate || config.dataset.labelReminderBody || 'Time to take {medicine}, {dosage}, {instruction}.';
        const text = fillVoiceTemplate(template, { medicine: medicineName, dosage, instruction });
        const utterance = new SpeechSynthesisUtterance(text);
        utterance.lang = selected === 'ml' ? 'ml-IN' : 'en-IN';
        if (voice) utterance.voice = voice;
        utterance.rate = 0.9;
        window.speechSynthesis.cancel();
        window.speechSynthesis.speak(utterance);
    }

    window.turnOnVoice = async function () {
        const config = document.getElementById('live-reminder-container');
        if (!('speechSynthesis' in window)) { announceText('Speech synthesis is not available in this browser.'); return; }
        const lang = config?.dataset.voiceLanguage || 'off';
        if (lang === 'off') { announceText('Choose English or Malayalam voice in Settings first.'); return; }
        const voice = await waitForVoice(lang);
        if (lang === 'ml' && !voice) {
            const message = config.dataset.voiceNoMl || 'Malayalam voice is not available. Install a Malayalam text-to-speech voice in device accessibility or text-to-speech settings, then reload this page.';
            announceText(message);
            speakEnglishFallback(message);
            return;
        }
        window.sessionStorage.setItem('voice-enabled', '1');
        const text = lang === 'ml' ? 'ശബ്ദ അറിയിപ്പുകൾ പ്രവർത്തനക്ഷമമാക്കി.' : 'Voice reminders are on.';
        const utterance = new SpeechSynthesisUtterance(text);
        utterance.lang = lang === 'ml' ? 'ml-IN' : 'en-IN';
        if (voice) utterance.voice = voice;
        window.speechSynthesis.speak(utterance);
        announceText(text);
    };

    window.readDoseAloud = function (button) {
        window.sessionStorage.setItem('voice-enabled', '1');
        const config = document.getElementById('live-reminder-container');
        const selected = config?.dataset.voiceLanguage || 'en';
        speakReminder(button.dataset.medicine, button.dataset.dosage, selected, `${button.dataset.time}. ${button.dataset.instruction}`);
    };

    window.readTodaysMedicines = function () {
        window.sessionStorage.setItem('voice-enabled', '1');
        const rows = [...document.querySelectorAll('.dashboard-dose-row')];
        rows.forEach((row, index) => {
            const button = row.querySelector('[data-medicine]');
            if (button) setTimeout(() => readDoseAloud(button), index * 4500);
        });
    };
    function announceActionConfirmation() {
        const flash = document.querySelector('main .alert-success, main .alert-warning, main .alert-info');
        if (!flash) return;
        const match = flash.textContent.match(/(?:Marked|Snoozed)\s+(.+?)(?:\s+as\s+(?:TAKEN|SKIPPED)|\s+for\s+10 minutes)/i);
        if (!match) return;
        const action = /Snoozed/i.test(flash.textContent) ? 'snoozed' : /SKIPPED/i.test(flash.textContent) ? 'skipped' : 'taken';
        const sentence = `${match[1]} marked as ${action}.`;
        announceText(sentence);
        const config = document.getElementById('live-reminder-container');
        if (config?.dataset.voiceLanguage !== 'off' && window.sessionStorage.getItem('voice-enabled') && 'speechSynthesis' in window) {
            const template = action === 'taken' ? config.dataset.voiceTakenTemplate : action === 'skipped' ? config.dataset.voiceSkippedTemplate : config.dataset.voiceSnoozedTemplate;
            const spoken = fillVoiceTemplate(template, { medicine: match[1] });
            waitForVoice(config.dataset.voiceLanguage).then(voice => {
                if (config.dataset.voiceLanguage === 'ml' && !voice) {
                    const message = config.dataset.voiceNoMl;
                    announceText(message);
                    speakEnglishFallback(message);
                    return;
                }
                const utterance = new SpeechSynthesisUtterance(spoken);
                utterance.lang = config.dataset.voiceLanguage === 'ml' ? 'ml-IN' : 'en-IN';
                if (voice) utterance.voice = voice;
                window.speechSynthesis.speak(utterance);
            });
        }
    }

    function formatTimeDisplay(value) {
        const match = /^(\d{1,2}):(\d{2})$/.exec(String(value || ''));
        if (!match) return value;
        const hour24 = Number(match[1]);
        const hour12 = hour24 % 12 || 12;
        return `${hour12}:${match[2]} ${hour24 < 12 ? 'AM' : 'PM'}`;
    }

    function showBrowserNotification(medicineName, dosage, scheduledTime, labels, bodyOverride) {
        if (!('Notification' in window)) return;
        if (Notification.permission === 'granted') {
            const body = bodyOverride || labels.reminderBody
                .replace('{time}', formatTimeDisplay(scheduledTime))
                .replace('{medicine}', medicineName)
                .replace('{dosage}', dosage);
            new Notification(labels.reminderTitle, {
                body,
                tag: `dose-${medicineName}-${scheduledTime}`
            });
            return true;
        }
        return false;
    }

    function renderInAppBanner(dueList, lang) {
        const container = document.getElementById('live-reminder-container');
        if (!container || !dueList.length) return;

        const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';
        const labels = {
            scheduled: container.dataset.labelScheduled,
            instructions: container.dataset.labelInstructions,
            taken: container.dataset.labelTaken,
            skipped: container.dataset.labelSkipped,
            snooze: container.dataset.labelSnooze,
            reminderTitle: container.dataset.labelReminderTitle,
            reminderBody: container.dataset.labelReminderBody,
            foodInstructions: {
                before_food: container.dataset.foodBefore,
                after_food: container.dataset.foodAfter,
                with_food: container.dataset.foodWith,
                any_time: container.dataset.foodAny
            }
        };
        container.innerHTML = '';

        dueList.forEach(dose => {
            const card = document.createElement('div');
            card.className = 'reminder-banner p-3 mb-3 shadow-sm';
            const foodInstruction = labels.foodInstructions[dose.food_instruction]
                || dose.food_instruction.replace('_', ' ');
            card.innerHTML = `
                <div class="d-flex flex-column flex-md-row justify-content-between align-items-md-center gap-3">
                    <div>
                        <span class="badge bg-warning text-dark mb-1">${labels.scheduled} • ${formatTimeDisplay(dose.scheduled_time)}</span>
                        <h5 class="mb-1 fw-bold">${dose.medicine_name} — ${dose.dosage}</h5>
                        <div class="text-muted small">${labels.instructions}: ${foodInstruction}</div>
                    </div>
                    <div class="d-flex flex-wrap gap-2">
                        <form method="POST" action="/reminders/confirm/${dose.id}/">
                            <input type="hidden" name="csrfmiddlewaretoken" value="${csrfToken}">
                            <input type="hidden" name="action" value="taken">
                            <button type="submit" class="btn btn-taken px-4">${labels.taken}</button>
                        </form>
                        <form method="POST" action="/reminders/confirm/${dose.id}/">
                            <input type="hidden" name="csrfmiddlewaretoken" value="${csrfToken}">
                            <input type="hidden" name="action" value="not_taken">
                            <button type="submit" class="btn btn-not-taken px-4">${labels.skipped}</button>
                        </form>
                        <form method="POST" action="/reminders/snooze/${dose.id}/">
                            <input type="hidden" name="csrfmiddlewaretoken" value="${csrfToken}">
                            <button type="submit" class="btn btn-outline-secondary btn-elder-lg">${labels.snooze}</button>
                        </form>
                    </div>
                </div>
            `;
            container.appendChild(card);

            if (!shownDoseIds.has(dose.id)) {
                shownDoseIds.add(dose.id);
                showBrowserNotification(dose.medicine_name, dose.dosage, dose.scheduled_time, labels);
                speakReminder(dose.medicine_name, dose.dosage, lang, labels.foodInstructions[dose.food_instruction] || '');
            }
        });
    }

    async function pollDueReminders() {
        const container = document.getElementById('live-reminder-container');
        if (!container) return;
        try {
            const resp = await fetch('/reminders/due/', { headers: { 'Accept': 'application/json' } });
            if (!resp.ok) return;
            const data = await resp.json();
            if (data.due && data.due.length > 0) {
                renderInAppBanner(data.due, data.language || 'en');
            }
        } catch (err) {
            // Silently ignore transient network errors
        }
    }

    window.testVoiceReminder = function (lang) {
        speakReminder('Paracetamol', '500mg', lang || 'en');
    };

    window.requestNotificationPermission = function () {
        if (!('Notification' in window)) return Promise.resolve('unsupported');
        if (Notification.permission === 'default') return Notification.requestPermission();
        return Promise.resolve(Notification.permission);
    };

    window.testBrowserNotification = async function () {
        const controls = document.getElementById('reminder-test-controls');
        const result = document.getElementById('browserNotificationTestResult');
        if (!controls || !result) return;

        if (!('Notification' in window)) {
            result.textContent = controls.dataset.browserTestUnsupported;
            return;
        }

        try {
            const permission = await window.requestNotificationPermission();
            if (permission !== 'granted') {
                result.textContent = permission === 'denied'
                    ? controls.dataset.browserTestBlocked
                    : controls.dataset.browserTestNotGranted;
                return;
            }

            const shown = showBrowserNotification(
                '',
                '',
                'test',
                { reminderTitle: controls.dataset.notificationTitle },
                controls.dataset.testMessage
            );
            result.textContent = shown
                ? controls.dataset.browserTestSuccess
                : controls.dataset.browserTestBlocked;
        } catch (error) {
            result.textContent = controls.dataset.browserTestBlocked;
        }
    };

    document.addEventListener('DOMContentLoaded', function () {
        announceActionConfirmation();
        pollDueReminders();
        setInterval(pollDueReminders, 30000);
    });
})();
