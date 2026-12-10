/* «KI-Modelle» (SS-1242 E11; web_interface/chat_routes.py): the company's model offers, administrators only.
 * GET/POST /chat/api/admin/offers, DELETE …/<id>. The key goes out once and is never shown; texts by textContent. */
(function () {
    'use strict';
    var main = document.querySelector('[data-ki-modelle]');
    if (!main) return;
    var api = main.getAttribute('data-api'), csrf = main.getAttribute('data-csrf') || '';
    var list = main.querySelector('[data-ki-offer-list]'), form = main.querySelector('[data-ki-offer-form]');
    function el(tag, text, cls) { var e = document.createElement(tag); if (text != null) e.textContent = String(text); if (cls) e.className = cls; return e; }
    function say(text) { var n = main.querySelector('[data-ki-offer-error]'); n.textContent = text || ''; n.hidden = !text; }
    function call(method, url, body) {
        var h = { 'Accept': 'application/json' };
        if (method !== 'GET') { h['Content-Type'] = 'application/json'; h['X-CSRF-Token'] = csrf; }
        return fetch(url, { method: method, credentials: 'same-origin', headers: h, body: body ? JSON.stringify(body) : undefined })
            .then(function (r) { return r.json().catch(function () { return {}; }).then(function (d) { return { status: r.status, data: d || {} }; }); })
            .catch(function () { return { status: 599, data: { text: 'Der KI-Dienst ist gerade nicht erreichbar.' } }; });
    }
    function load() {
        call('GET', api).then(function (r) {
            list.textContent = '';
            if (r.status !== 200) { say(r.data.text || 'Die Modelle sind nicht lesbar.'); return; }
            say('');
            var offers = r.data.offers || [];
            main.querySelector('[data-ki-offer-empty]').hidden = offers.length > 0;
            offers.forEach(function (o) {
                var tr = el('tr');
                tr.appendChild(el('td', (o.model || o.key) + (o.is_default ? ' (Standard)' : '')));
                tr.appendChild(el('td', (o.provider || '') + (o.url_host ? ' · ' + o.url_host : '')));
                tr.appendChild(el('td', (o.efforts || []).join(', ') + (o.default_effort ? ' (Standard: ' + o.default_effort + ')' : '')));
                tr.appendChild(el('td', (o.price_in != null ? o.price_in : '?') + ' / ' + (o.price_out != null ? o.price_out : '?')));
                var notes = el('td', o.notes || ''); notes.setAttribute('dir', 'auto'); tr.appendChild(notes);
                var td = el('td');
                if (o.id) {
                    var b = el('button', 'Entfernen'); b.type = 'button';
                    b.addEventListener('click', function () {
                        if (!window.confirm('Dieses Modell wirklich entfernen? Laufende Chats behalten ihr Modell bis zum nächsten Zug.')) return;
                        call('DELETE', api + '/' + encodeURIComponent(o.id)).then(function (d) { if (d.status >= 300) say(d.data.text || 'Nicht entfernt.'); load(); });
                    });
                    td.appendChild(b);
                } else td.appendChild(el('span', 'aus der Konfiguration', 'k-muted k-small'));
                tr.appendChild(td);
                list.appendChild(tr);
            });
        });
    }
    form.addEventListener('submit', function (ev) {
        ev.preventDefault();
        var f = form.elements;
        var body = { provider: f.provider.value, url: f.url.value, model: f.model.value.trim(),
                     efforts: f.efforts.value.split(',').map(function (s) { return s.trim(); }).filter(Boolean),
                     default_effort: f.default_effort.value.trim() || null, notes: f.notes.value,
                     price_in: Number(f.price_in.value), price_out: Number(f.price_out.value),
                     max_tokens: Number(f.max_tokens.value || 8192), is_default: f.is_default.checked };
        if (f.key.value) body.key = f.key.value;
        var btn = form.querySelector('button[type=submit]'); btn.disabled = true;
        call('POST', api, body).then(function (r) {
            btn.disabled = false;
            f.key.value = '';                          // never kept in the page
            if (r.status !== 201 && r.status !== 200) { say(r.data.text || 'Das Modell wurde nicht gespeichert.'); return; }
            form.reset(); say(''); load();
        });
    });
    load();
})();
