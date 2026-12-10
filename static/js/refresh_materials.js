(() => {
'use strict';

// Manual GetMaterials sync belongs on the operator screen, not in 1C settings.
const button = document.getElementById('refreshMaterials');
const message = document.getElementById('message-in');
let inProgress = false;

button.addEventListener('click', async () => {
    if (inProgress) return;
    inProgress = true;
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
    message.textContent = 'Запрашиваем партии и остатки сырья из 1С…';
    try {
        const response = await fetch('/api/settings/refresh-materials', {
            method: 'POST',
            cache: 'no-store',
            credentials: 'same-origin',
            headers: {
                Accept: 'application/json',
                'Content-Type': 'application/json',
                'X-ARM-Settings': '1'
            },
            body: '{}'
        });
        const result = await response.json();
        if (!response.ok) {
            throw new Error(result.error || result.message || 'Ошибка обновления сырья: HTTP ' + response.status);
        }
        if (result.ok !== true) {
            message.textContent = result.message || 'Не удалось обновить сырьё.';
            return;
        }
        const refreshed = await window.refreshArmJournal?.();
        message.textContent = refreshed === true
            ? (result.message || 'Остатки сырья обновлены из 1С.')
            : 'Остатки сырья получены из 1С, но экран не обновился. Обновите страницу.';
    } catch (error) {
        message.textContent = error.message || 'Не удалось обновить сырьё.';
    } finally {
        inProgress = false;
        button.disabled = false;
        button.setAttribute('aria-busy', 'false');
    }
});
})();
