(function () {
    const shownDoseIds = new Set();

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

    function showBrowserNotification(medicineName, dosage, scheduledTime) {
        if (!('Notification' in window)) return;
        if (Notification.permission === 'granted') {
            new Notification('MediCare Elder - Medicine Reminder', {
                body: `Time (${scheduledTime}) to take ${medicineName} (${dosage}).`,
                tag: `dose-${medicineName}-${scheduledTime}`
            });
        }
    }

    function renderInAppBanner(dueList, lang) {
        const container = document.getElementById('live-reminder-container');
        if (!container || !dueList.length) return;

        const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content') || '';
        container.innerHTML = '';

        dueList.forEach(dose => {
            const card = document.createElement('div');
            card.className = 'reminder-banner p-3 mb-3 shadow-sm';
            card.innerHTML = `
                <div class="d-flex flex-column flex-md-row justify-content-between align-items-md-center gap-3">
                    <div>
                        <span class="badge bg-warning text-dark mb-1">Due Now • ${dose.scheduled_time}</span>
                        <h5 class="mb-1 fw-bold">${dose.medicine_name} — ${dose.dosage}</h5>
                        <div class="text-muted small">Instruction: ${dose.food_instruction.replace('_', ' ')}</div>
                    </div>
                    <div class="d-flex flex-wrap gap-2">
                        <form method="POST" action="/reminders/confirm/${dose.id}/">
                            <input type="hidden" name="csrf_token" value="${csrfToken}">
                            <input type="hidden" name="action" value="taken">
                            <button type="submit" class="btn btn-taken px-4">TAKEN</button>
                        </form>
                        <form method="POST" action="/reminders/confirm/${dose.id}/">
                            <input type="hidden" name="csrf_token" value="${csrfToken}">
                            <input type="hidden" name="action" value="not_taken">
                            <button type="submit" class="btn btn-not-taken px-4">NOT TAKEN</button>
                        </form>
                        <form method="POST" action="/reminders/snooze/${dose.id}/">
                            <input type="hidden" name="csrf_token" value="${csrfToken}">
                            <button type="submit" class="btn btn-outline-secondary btn-elder-lg">Snooze 10m</button>
                        </form>
                    </div>
                </div>
            `;
            container.appendChild(card);

            if (!shownDoseIds.has(dose.id)) {
                shownDoseIds.add(dose.id);
                showBrowserNotification(dose.medicine_name, dose.dosage, dose.scheduled_time);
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
        if ('Notification' in window && Notification.permission === 'default') {
            Notification.requestPermission();
        }
    };

    document.addEventListener('DOMContentLoaded', function () {
        pollDueReminders();
        setInterval(pollDueReminders, 30000);
    });
})();
