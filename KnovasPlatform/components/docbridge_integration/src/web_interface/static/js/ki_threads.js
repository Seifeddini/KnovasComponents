/* «KI-Threads» (SS-1243 S1, S4, S5, S7, S8, S9; web_interface/agents_view_routes.py).
 *
 * The list polls GET /ki-threads/api/threads every 5 s with If-None-Match (304 when nothing changed), every 60 s
 * while the tab is hidden. An answer's buttons are disabled while it is sent (one answer per card). A click opens the drawer: goal, checklist, the open card, «Gelesen» and «Verlauf».
 * Every text from the service is set with textContent, never as HTML. Commands send X-CSRF-Token.
 */
(function () {
    'use strict';
    var main = document.querySelector('[data-ki-threads]');
    if (!main) return;
    var api = main.getAttribute('data-api');
    var csrf = main.getAttribute('data-csrf') || '';
    var listEl = main.querySelector('[data-ki-threads-list]');
    var drawer = main.querySelector('[data-ki-drawer]');
    var etag = null, open = null, openTag = null, timer = null;
    var STATES = { queued: 'wartet auf Start', running: 'läuft', waiting: 'wartet auf Sie', done: 'fertig',
                   failed: 'abgebrochen', stopped: 'angehalten' };

    function el(tag, text, cls) {
        var e = document.createElement(tag);
        if (text !== undefined && text !== null) e.textContent = String(text);
        if (cls) e.className = cls;
        return e;
    }
    function show(node, on) { if (node) node.hidden = !on; }
    function say(sel, text) { var n = main.querySelector(sel); if (n) { n.textContent = text || ''; show(n, !!text); } }

    function call(method, url, body, tag) {
        var headers = { 'Accept': 'application/json' };
        if (method !== 'GET') { headers['Content-Type'] = 'application/json'; headers['X-CSRF-Token'] = csrf; }
        if (tag) headers['If-None-Match'] = tag;
        return fetch(url, { method: method, credentials: 'same-origin', headers: headers,
                            body: body ? JSON.stringify(body) : undefined })
            .then(function (r) {
                if (r.status === 304) return { status: 304 };
                return r.json().catch(function () { return {}; }).then(function (data) {
                    return { status: r.status, data: data, etag: r.headers.get('ETag') };
                });
            })
            .catch(function () { return { status: 599, data: { text: 'Der KI-Dienst ist gerade nicht erreichbar.' } }; });
    }

    function threadUrl(id, tail) { return api + '/' + encodeURIComponent(id) + (tail || ''); }

    // -- the list ---------------------------------------------------------------------------------------------
    function drawList(data) {
        listEl.textContent = '';
        var threads = data.threads || [];
        show(main.querySelector('[data-ki-empty]'), threads.length === 0);
        var badge = main.querySelector('[data-ki-waiting]');
        if (badge) { badge.textContent = data.waiting ? data.waiting + ' warten' : ''; show(badge, !!data.waiting); }
        threads.forEach(function (t) {
            var li = el('li', null, 'ki-thread ki-' + t.state);
            var btn = el('button', null, 'ki-thread-open');
            btn.type = 'button';
            btn.appendChild(el('span', t.goal || '(ohne Ziel)', 'ki-thread-goal'));
            btn.lastChild.setAttribute('dir', 'auto');
            var done = (t.checklist || []).filter(function (c) { return c.done; }).length;
            var meta = (STATES[t.state] || t.state) + ' · ' + t.project +
                ((t.checklist || []).length ? ' · ' + done + '/' + t.checklist.length + ' Schritte' : '');
            btn.appendChild(el('span', meta, 'ki-thread-meta k-muted'));
            btn.addEventListener('click', function () { openThread(t.id); });
            li.appendChild(btn);
            listEl.appendChild(li);
        });
    }
    function poll() {
        call('GET', api, null, etag).then(function (r) {
            if (r.status === 200) { etag = r.etag; say('[data-ki-list-error]', ''); drawList(r.data || {}); }
            else if (r.status !== 304) say('[data-ki-list-error]', (r.data && r.data.text) || 'Die Liste ist nicht lesbar.');
            if (open) refreshOpen();
        }).then(schedule, schedule);
    }
    function schedule() {
        clearTimeout(timer);
        timer = setTimeout(poll, document.hidden ? 60000 : 5000);
    }

    // -- the drawer -------------------------------------------------------------------------------------------
    function openThread(id) {
        open = id; openTag = null;
        show(drawer, true);
        refreshOpen();
        loadReads(); loadTranscript();
        drawer.scrollIntoView({ block: 'start' });
    }
    function refreshOpen() {
        var id = open;
        call('GET', threadUrl(id), null, openTag).then(function (r) {
            if (id !== open || r.status === 304) return;
            if (r.status !== 200) { say('[data-ki-card-error]', (r.data && r.data.text) || 'Der Thread ist nicht lesbar.'); return; }
            openTag = r.etag;
            drawThread(r.data);
        });
    }
    function drawThread(t) {
        drawer.querySelector('[data-ki-goal]').textContent = t.goal || '(ohne Ziel)';
        var state = (STATES[t.state] || t.state) + ' · ' + t.steps + ' Schritte · CHF ' + Number(t.spent_chf || 0).toFixed(2);
        if (t.end_reason) state += ' · ' + t.end_reason;
        drawer.querySelector('[data-ki-state]').textContent = state;
        var ol = drawer.querySelector('[data-ki-checklist]');
        ol.textContent = '';
        (t.checklist || []).forEach(function (c) {
            var li = el('li', c.text, 'ki-step ki-step-' + c.state);
            li.setAttribute('dir', 'auto');
            if (c.state === 'current') li.setAttribute('aria-current', 'step');
            ol.appendChild(li);
        });
        drawCard(t);
        show(drawer.querySelector('[data-ki-stop]'), ['queued', 'running', 'waiting'].indexOf(t.state) >= 0);
    }

    // -- cards (protocol v1) ----------------------------------------------------------------------------------
    function drawCard(t) {
        var box = drawer.querySelector('[data-ki-card]');
        var q = t.open_question;
        if (!q || t.state !== 'waiting') { box.textContent = ''; show(box, false); box.removeAttribute('data-q'); return; }
        if (box.getAttribute('data-q') === q.question_id) return;      // the person may be typing: keep it
        box.textContent = '';
        box.setAttribute('data-q', q.question_id);
        show(box, true);
        var sending = false;
        var lock = function (on) {
            sending = on;
            Array.prototype.forEach.call(box.querySelectorAll('button, input, select, textarea'), function (n) { n.disabled = on; });
        };
        var send = function (extra) {
            if (sending) return;
            var body = { question_id: q.question_id };
            Object.keys(extra).forEach(function (k) { body[k] = extra[k]; });
            lock(true);
            call('POST', threadUrl(t.id, '/answer'), body).then(function (r) {
                lock(false);
                if (r.status === 200 || r.status === 202) {
                    // SS-1599 (E15): an approved change set was written as the person; its result stays readable.
                    say('[data-ki-card-error]', (r.data && ((r.data.write && r.data.write.text) || (r.data.page && r.data.page.text))) || '');
                    box.removeAttribute('data-q'); openTag = null; refreshOpen(); }
                else { say('[data-ki-card-error]', (r.data && r.data.text) || 'Die Antwort wurde nicht angenommen.');
                       if (r.data && r.data.reason === 'question_changed') { box.removeAttribute('data-q'); openTag = null; refreshOpen(); } }
            });
        };
        window.KnovasCards.render(q, box, send, { threadId: t.id });
    }

    // -- panels -----------------------------------------------------------------------------------------------
    function loadReads() {
        var id = open;
        call('GET', threadUrl(id, '/reads')).then(function (r) {
            if (id !== open) return;
            var ul = drawer.querySelector('[data-ki-reads-list]'); ul.textContent = '';
            var note = drawer.querySelector('[data-ki-reads-note]');
            if (r.status !== 200) { note.textContent = 'Nicht lesbar.'; return; }
            (r.data.named || []).forEach(function (n) { var li = el('li', n.name); li.setAttribute('dir', 'auto'); ul.appendChild(li); });
            var parts = [r.data.calls + ' Abfragen'];
            if (r.data.hidden) parts.push(r.data.hidden + ' Knoten, die Sie nicht sehen dürfen oder die nicht mehr da sind');
            if (r.data.unnamed) parts.push(r.data.unnamed + ' Knoten, deren Namen das Brain gerade nicht rechtzeitig geliefert hat');
            note.textContent = parts.join(' · ');
        });
    }
    function loadTranscript() {
        var id = open;
        call('GET', threadUrl(id, '/transcript')).then(function (r) {
            if (id !== open || r.status !== 200) return;
            var ol = drawer.querySelector('[data-ki-transcript-list]'); ol.textContent = '';
            (r.data.steps || []).forEach(function (s) {
                var li = el('li', null, 'ki-step-' + s.kind);
                if (s.kind === 'model_turn') {
                    if (s.text) { var p = el('p', s.text); p.setAttribute('dir', 'auto'); li.appendChild(p); }
                    if ((s.tools || []).length) li.appendChild(el('p', 'Werkzeuge: ' + s.tools.join(', '), 'k-muted k-small'));
                } else {
                    li.appendChild(el('p', (s.results || []).map(function (x) { return x.tool + (x.is_error ? ' (Fehler)' : ''); }).join(', '),
                                      'k-muted k-small'));
                }
                ol.appendChild(li);
            });
        });
    }
    drawer.querySelector('[data-ki-reads]').addEventListener('toggle', function () { if (this.open && open) loadReads(); });
    drawer.querySelector('[data-ki-transcript]').addEventListener('toggle', function () { if (this.open && open) loadTranscript(); });
    drawer.querySelector('[data-ki-stop]').addEventListener('click', function () {
        if (!open || !window.confirm('Den Thread wirklich anhalten?')) return;
        call('POST', threadUrl(open, '/stop'), {}).then(function () { openTag = null; refreshOpen(); etag = null; poll(); });
    });

    // -- start ------------------------------------------------------------------------------------------------
    var start = main.querySelector('[data-ki-start]');
    var endpointSelect = main.querySelector('[data-ki-endpoints]');
    if (endpointSelect) {
        call('GET', api.replace(/\/ki-threads\/api\/threads$/, '/ki-zugaenge/api/endpoints')).then(function (r) {
            if (r.status !== 200 || !r.data.allowed) { endpointSelect.parentNode && (endpointSelect.disabled = true); return; }
            (r.data.endpoints || []).forEach(function (e) {
                var o = el('option', e.model + ' (eigener Zugang …' + e.key_last4 + ')'); o.value = e.id; endpointSelect.appendChild(o);
            });
        });
    }
    if (start) start.addEventListener('submit', function (ev) {
        ev.preventDefault();
        var checklist = start.elements.checklist.value.split('\n').map(function (s) { return s.trim(); }).filter(Boolean);
        var body = { project: start.elements.project.value, goal: start.elements.goal.value, checklist: checklist };
        if (endpointSelect && endpointSelect.value) body.endpoint = endpointSelect.value;
        call('POST', api, body).then(function (r) {
            if (r.status === 201) { start.reset(); say('[data-ki-start-error]', ''); etag = null; poll(); openThread(r.data.id); }
            else say('[data-ki-start-error]', (r.data && r.data.text) || 'Der Thread wurde nicht gestartet.');
        });
    });

    document.addEventListener('visibilitychange', function () { if (!document.hidden) poll(); });
    poll();
})();
