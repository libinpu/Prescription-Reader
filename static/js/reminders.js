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

    function speakReminder(medicineName, dosage, lang) {
        if (!('speechSynthesis' in window)) return;
        window.speechSynthesis.cancel();

        const text = lang === 'ml'
            ? `മരുന്ന് കഴിക്കേണ്ട സമയമായി. ദയവായി ${medicineName}, ${dosage} കഴിക്കുക.`
            : `Time to take your medicine. Please take ${medicineName}, ${dosage}.`;

        const utterance = new SpeechSynthesisUtterance(text);
        const voices = window.speechSynthesis.getVoices();
        if (lang === 'ml') {
            const mlVoice = voices.find(v => v.lang && v.lang.toLowerCase().startsWith('ml'));
            if (mlVoice) {
                utterance.voice = mlVoice;
                utterance.lang = mlVoice.lang;
            } else {
                utterance.lang = 'en-IN';
                utterance.text = `Time to take your medicine. Please take ${medicineName}, ${dosage}.`;
            }
        } else {
            utterance.lang = 'en-US';
        }
        utterance.rate = 0.9;
        window.speechSynthesis.speak(utterance);
    }

    function showBrowserNotification(medicineName, dosage, scheduledTime, labels, bodyOverride) {
        if (!('Notification' in window)) return;
        if (Notification.permission === 'granted') {
            const body = bodyOverride || labels.reminderBody
                .replace('{time}', scheduledTime)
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
                        <span class="badge bg-warning text-dark mb-1">${labels.scheduled} • ${dose.scheduled_time}</span>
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
                speakReminder(dose.medicine_name, dose.dosage, lang);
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
        pollDueReminders();
        setInterval(pollDueReminders, 30000);
    });
})();
