/* Sprachmodelle (DEC-0086): connections to Anthropic and OpenAI, and the models of each.
 *
 * Keys are write-only. The list never contains a key. Nothing here is written with innerHTML from server text.
 */
(function () {
    'use strict';
    const box = document.getElementById('assistantBackends');
    const list = document.getElementById('assistantBackendsList');
    if (!box || !list) return;
    const csrf = box.dataset.csrf || '';

    function el(tag, attrs, children) {
        const node = document.createElement(tag);
        Object.entries(attrs || {}).forEach(([k, v]) => {
            if (v === undefined || v === null || v === false) return;
            if (k === 'text') node.textContent = v;
            else if (k === 'value') node.value = v;
            else node.setAttribute(k, v === true ? '' : String(v));
        });
        (children || []).forEach((c) => { if (c) node.appendChild(c); });
        return node;
    }

    async function call(path, method, body) {
        const init = { credentials: 'same-origin', headers: { 'X-CSRF-Token': csrf } };
        if (method) {
            init.method = method;
            init.headers['Content-Type'] = 'application/json';
            init.body = JSON.stringify(body || {});
        }
        const resp = await fetch(path, init);
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) throw new Error(data.error || `Fehler ${resp.status}`);
        return data;
    }

    function note(text, ok) {
        return el('p', { class: ok ? 'platform-settings-ok' : 'platform-settings-error', role: 'status', text: text });
    }

    function render(data) {
        list.textContent = '';
        (data.backends || []).forEach((backend) => {
            const status = el('p', { class: 'platform-settings-note',
                text: `${backend.kind} · Schlüssel ${backend.key_set ? 'gesetzt' : 'nicht gesetzt'}` });
            const models = el('ul', { class: 'assistant-models' });
            (backend.models || []).forEach((model) => {
                const row = el('li', { class: 'assistant-model' });
                row.appendChild(el('span', { text: model.label && model.label !== model.id
                    ? `${model.label} (${model.id})` : model.id }));
                if (model.selected) row.appendChild(el('span', { class: 'platform-settings-ok', text: 'gewählt' }));
                const use = el('button', { type: 'button', class: 'btn btn-outline', text: 'Verwenden' });
                use.addEventListener('click', () => act(() => call(
                    `/api/settings/assistant/backends/${encodeURIComponent(backend.id)}/models/${encodeURIComponent(model.id)}/select`,
                    'POST', {})));
                const remove = el('button', { type: 'button', class: 'btn btn-outline', text: 'Entfernen' });
                remove.addEventListener('click', () => act(() => call(
                    `/api/settings/assistant/backends/${encodeURIComponent(backend.id)}/models/${encodeURIComponent(model.id)}`,
                    'DELETE', {})));
                row.appendChild(use);
                row.appendChild(remove);
                models.appendChild(row);
            });
            const modelId = el('input', { type: 'text', placeholder: 'Modell-Id', autocomplete: 'off' });
            const modelLabel = el('input', { type: 'text', placeholder: 'Bezeichnung', autocomplete: 'off' });
            const addModel = el('button', { type: 'button', class: 'btn btn-outline', text: 'Modell hinzufügen' });
            addModel.addEventListener('click', () => act(() => call(
                `/api/settings/assistant/backends/${encodeURIComponent(backend.id)}/models`,
                'POST', { id: modelId.value, label: modelLabel.value })));
            const key = el('input', { type: 'password', autocomplete: 'new-password',
                placeholder: backend.key_set ? 'Schlüssel ersetzen' : 'Schlüssel' });
            const saveKey = el('button', { type: 'button', class: 'btn btn-outline', text: 'Schlüssel speichern' });
            saveKey.addEventListener('click', () => act(() => call(
                `/api/settings/assistant/backends/${encodeURIComponent(backend.id)}`,
                'PATCH', { api_key: key.value })));
            const test = el('button', { type: 'button', class: 'btn btn-outline', text: 'Verbindung testen' });
            const testOut = el('span', { role: 'status' });
            test.addEventListener('click', async () => {
                testOut.textContent = 'wird geprüft …';
                try {
                    const result = await call(
                        `/api/settings/assistant/backends/${encodeURIComponent(backend.id)}/test`,
                        'POST', { api_key: key.value || null });
                    testOut.textContent = result.ok ? result.message : `Fehler: ${result.error}`;
                } catch (err) {
                    testOut.textContent = `Fehler: ${err.message}`;
                }
            });
            const card = el('section', { class: 'assistant-backend' }, [
                el('h3', { text: backend.label || backend.id }),
                status,
                models,
                el('div', { class: 'assistant-backend-add' }, [modelId, modelLabel, addModel]),
                el('div', { class: 'assistant-backend-add' }, [key, saveKey, test, testOut]),
            ]);
            if (!backend.builtin) {
                const removeBackend = el('button', { type: 'button', class: 'btn btn-outline', text: 'Anschluss entfernen' });
                removeBackend.addEventListener('click', () => act(() => call(
                    `/api/settings/assistant/backends/${encodeURIComponent(backend.id)}`, 'DELETE', {})));
                card.appendChild(removeBackend);
            }
            list.appendChild(card);
        });
        const kind = el('select', {}, [
            el('option', { value: 'openai', text: 'OpenAI' }),
            el('option', { value: 'anthropic', text: 'Anthropic' }),
        ]);
        const ident = el('input', { type: 'text', placeholder: 'Kennung', autocomplete: 'off' });
        const label = el('input', { type: 'text', placeholder: 'Bezeichnung', autocomplete: 'off' });
        const add = el('button', { type: 'button', class: 'btn', text: 'Anschluss hinzufügen' });
        add.addEventListener('click', () => act(() => call('/api/settings/assistant/backends', 'POST',
            { kind: kind.value, id: ident.value, label: label.value })));
        list.appendChild(el('div', { class: 'assistant-backend-add' }, [kind, ident, label, add]));
    }

    async function act(run) {
        try {
            render(await run());
        } catch (err) {
            list.appendChild(note(err.message, false));
        }
    }

    call('/api/settings/assistant/backends').then(render).catch((err) => {
        list.textContent = '';
        list.appendChild(note(err.message, false));
    });
})();
