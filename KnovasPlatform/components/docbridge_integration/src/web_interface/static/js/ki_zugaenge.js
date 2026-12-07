/* «Meine KI-Zugänge» (SS-1243 S15). Lists, adds and removes the person's own model endpoints. The key field is
 * cleared after each send; the page never receives a key back, only its last four characters. */
(function () {
    'use strict';
    var main = document.querySelector('[data-ki-zugaenge]');
    if (!main) return;
    var api = main.getAttribute('data-api'), csrf = main.getAttribute('data-csrf') || '';
    var list = main.querySelector('[data-ki-endpoint-list]'), form = main.querySelector('[data-ki-endpoint-form]');
    var err = main.querySelector('[data-ki-endpoint-error]');
    function say(text) { err.textContent = text || ''; err.hidden = !text; }
    function call(method, url, body) {
        var h = { 'Accept': 'application/json' };
        if (method !== 'GET') { h['Content-Type'] = 'application/json'; h['X-CSRF-Token'] = csrf; }
        return fetch(url, { method: method, credentials: 'same-origin', headers: h, body: body ? JSON.stringify(body) : undefined })
            .then(function (r) { return r.json().catch(function () { return {}; }).then(function (d) { return { status: r.status, data: d }; }); })
            .catch(function () { return { status: 599, data: {} }; });
    }
    function load() {
        call('GET', api).then(function (r) {
            list.textContent = '';
            if (r.status !== 200) { say((r.data && r.data.text) || 'Die Zugänge sind nicht lesbar.'); return; }
            if (!r.data.allowed) { form.hidden = true; say('Eigene Zugänge sind für Ihren Mandanten nicht freigeschaltet.'); }
            if (r.data.tenant) {
                var t = document.createElement('li');
                t.textContent = 'Modell Ihres Mandanten: ' + r.data.tenant.model + ' (' + r.data.tenant.host + ')';
                list.appendChild(t);
            }
            (r.data.endpoints || []).forEach(function (e) {
                var li = document.createElement('li');
                li.textContent = e.model + ' · ' + e.url + ' · Schlüssel …' + e.key_last4 + ' ';
                var b = document.createElement('button'); b.type = 'button'; b.textContent = 'Entfernen';
                b.addEventListener('click', function () {
                    if (!window.confirm('Diesen Zugang entfernen? Threads, die ihn nutzen, halten an.')) return;
                    call('DELETE', api + '/' + encodeURIComponent(e.id)).then(load);
                });
                li.appendChild(b); list.appendChild(li);
            });
        });
    }
    form.addEventListener('submit', function (ev) {
        ev.preventDefault();
        var f = form.elements;
        var body = { provider: f.provider.value, url: f.url.value, model: f.model.value, key: f.key.value,
                     price_in: Number(f.price_in.value), price_out: Number(f.price_out.value) };
        f.key.value = '';
        call('POST', api, body).then(function (r) {
            if (r.status === 201) { say(''); form.reset(); load(); }
            else say((r.data && r.data.text) || 'Der Zugang wurde nicht gespeichert (' + ((r.data && r.data.reason) || r.status) + ').');
        });
    });
    load();
})();
