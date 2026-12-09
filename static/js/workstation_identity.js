/* Read-only identity: independent of the editable settings draft and its tabs. */
(() => {
    'use strict';
    const dialog = document.getElementById('armSettingsDialog');
    const field = document.getElementById('workstationId');
    const copy = document.getElementById('copyWorkstationId');
    const message = document.getElementById('workstationIdStatus');
    const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
    let active = null, generation = 0;

    function status(text) { message.textContent = text; }
    async function loadIdentity() {
        if (!dialog.open) return;
        active?.abort();
        const token = ++generation;
        const controller = new AbortController();
        active = controller;
        field.value = '';
        copy.disabled = true;
        status('Загрузка идентификатора…');
        const timeout = setTimeout(() => controller.abort(), 5000);
        try {
            const response = await fetch('/api/workstation/identity', {
                cache: 'no-store', credentials: 'same-origin', signal: controller.signal,
                headers: {Accept: 'application/json'}
            });
            const data = await response.json();
            if (token !== generation || !dialog.open) return;
            if (!response.ok || !uuid.test(data.workstation_id || '') ||
                data.workstation_id === '00000000-0000-0000-0000-000000000000') {
                throw new Error('identity unavailable');
            }
            field.value = data.workstation_id;
            copy.disabled = false;
            status('');
        } catch (_) {
            if (token === generation && dialog.open) {
                status('Идентификатор недоступен. Проверьте сервер и откройте настройки повторно.');
            }
        } finally {
            clearTimeout(timeout);
            if (token === generation) active = null;
        }
    }
    document.getElementById('openArmSettings').addEventListener('click', loadIdentity);
    dialog.addEventListener('close', () => {
        generation++;
        active?.abort();
        active = null;
        field.value = '';
        copy.disabled = true;
        status('');
    });
    copy.addEventListener('click', async () => {
        if (copy.disabled || !uuid.test(field.value)) return;
        const value = field.value, token = generation;
        let copied = false;
        try {
            if (navigator.clipboard?.writeText) {
                await navigator.clipboard.writeText(value);
                copied = true;
            }
        } catch (_) { /* Non-secure HTTP/denied clipboard: try selection-based copy. */ }
        if (token !== generation || !dialog.open) return;
        if (!copied) {
            field.focus();
            field.select();
            field.setSelectionRange(0, value.length);
            try { copied = document.execCommand('copy') === true; } catch (_) { /* Leave selected. */ }
        }
        if (copied) copy.focus();
        status(copied ? 'Скопировано' : 'Браузер запретил копирование. Идентификатор выделен для копирования.');
    });
})();
