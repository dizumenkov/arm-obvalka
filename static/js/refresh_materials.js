(() => {
'use strict';

// Manual and optional periodic GetMaterials use the same guarded endpoint.
// Only one refresh is in flight; automatic attempts stop when the page closes.
const button = document.getElementById('refreshMaterials');
const message = document.getElementById('message-in');
let inProgress = false;
let refreshIntervalSeconds = 0, timer = null, policyEpoch = 0;

async function refreshMaterials() {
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
}

function scheduleAutoRefresh() {
    if (!refreshIntervalSeconds) return;
    const epoch = policyEpoch;
    timer = setTimeout(async () => {
        timer = null;
        if (epoch !== policyEpoch) return;
        // Do not poll while the terminal is hidden or the settings modal is open.
        if (!document.hidden && !document.getElementById('armSettingsDialog')?.open) {
            await refreshMaterials();
        }
        if (epoch === policyEpoch) scheduleAutoRefresh();
    }, refreshIntervalSeconds * 1000);
}

function configureMaterialsRefresh(value) {
    const seconds = Number(value);
    const valid = Number.isInteger(seconds) && (seconds === 0 || (seconds >= 30 && seconds <= 86400));
    if (!valid) return;
    policyEpoch++;
    if (timer !== null) clearTimeout(timer);
    timer = null;
    refreshIntervalSeconds = seconds;
    scheduleAutoRefresh();
}

button.addEventListener('click', refreshMaterials);
window.configureMaterialsRefresh = configureMaterialsRefresh;

// Fetch only the local, password-masked settings to initialize the timer.
// Settings saves call configureMaterialsRefresh directly; a stale initial read
// must never overwrite a newer saved interval.
const initialEpoch = policyEpoch;
fetch('/api/settings', {cache:'no-store',credentials:'same-origin',headers:{Accept:'application/json'}})
    .then(response => response.ok ? response.json() : null)
    .then(data => {
        if (policyEpoch === initialEpoch && data?.one_c) {
            configureMaterialsRefresh(data.one_c.materials_refresh_interval_seconds);
            window.applyArmMinimumStock?.(data.one_c.min_stock_kg);
        }
    })
    .catch(() => {}); // Manual refresh remains available if settings are unreadable.
})();
