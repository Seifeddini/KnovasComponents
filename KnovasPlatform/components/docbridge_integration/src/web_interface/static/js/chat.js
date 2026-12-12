/* «KI-Chat» (SS-1242 E11; web_interface/chat_routes.py), simplified 12 Dec 2026: one orchestrator chat per project.
 *
 * Left: the person's chats. Each chat is a project (GET /chat/api/projects) and its «Projekt-Chat», the open thread of
 * kind orch; the threads that chat started fold under it while it is open. «Neuer Chat» opens an empty conversation:
 * its first message creates the project (named after the message) and starts the project's chat with it.
 * Middle: the open chat. The transcript (/ki-threads/api/threads/<id>/transcript) gives the person's delivered
 * messages and the model's turns; the thread (…/<id>) gives the state, the open card and the messages not read yet.
 * A message goes to POST /chat/api/threads/<id>/messages with the turn card it answers (seen_question_id); a
 * question_changed answer re-reads and sends once more to the new turn (E8 O8). Any other card is answered on the
 * card (ki_cards.js), never by a message. Steps, cost and reads sit behind «Details».
 * Polling: the list every 5 s and the open thread every 3 s with If-None-Match (304 when nothing changed); 60 s while
 * the tab is hidden. Model text goes through KnovasMarkdown (escapes first); everything else is textContent.
 */
(function () {
    'use strict';
    var root = document.querySelector('[data-chat]');
    if (!root) return;
    var csrf = root.getAttribute('data-csrf') || '';
    var isAdmin = root.getAttribute('data-admin') === 'true';
    var chatApi = root.getAttribute('data-api');
    var threadsApi = root.getAttribute('data-threads-api');
    var projectsApi = root.getAttribute('data-projects-api');
    var modelsApi = root.getAttribute('data-models-api');
    var $ = function (sel) { return root.querySelector(sel); };
    var el = window.KnovasCards.el;

    var STATES = { queued: 'startet …', running: 'denkt …', waiting: '', done: 'fertig',
                   failed: 'abgebrochen', stopped: 'angehalten' };
    var ENDED = { done: 1, failed: 1, stopped: 1 };

    var projects = [], threads = [], listTag = null, models = [];
    // cur: the open chat. {id, project, kind, draft: bool, tag, steps, card, thread}
    var cur = null, listTimer = null, openTimer = null;

    function show(node, on) { if (node) node.hidden = !on; }
    function say(sel, value) { var n = $(sel); if (n) { n.textContent = value || ''; show(n, !!value); } }

    function call(method, url, body, tag) {
        var headers = { 'Accept': 'application/json' };
        if (method !== 'GET') { headers['Content-Type'] = 'application/json'; headers['X-CSRF-Token'] = csrf; }
        if (tag) headers['If-None-Match'] = tag;
        return fetch(url, { method: method, credentials: 'same-origin', headers: headers,
                            body: body ? JSON.stringify(body) : undefined })
            .then(function (r) {
                if (r.status === 304) return { status: 304 };
                return r.json().catch(function () { return {}; }).then(function (data) {
                    return { status: r.status, data: data || {}, etag: r.headers.get('ETag') };
                });
            })
            .catch(function () { return { status: 599, data: { text: 'Der KI-Dienst ist gerade nicht erreichbar.' } }; });
    }
    function tUrl(id, tail) { return threadsApi + '/' + encodeURIComponent(id) + (tail || ''); }
    function cUrl(id, tail) { return chatApi + '/' + encodeURIComponent(id) + (tail || ''); }

    // -- threads ---------------------------------------------------------------------------------------------
    function cardOf(t) { return t && t.state === 'waiting' ? t.open_question : null; }
    function needsYou(t) { var q = cardOf(t); return !!q && !ENDED[t.state]; }
    function title(t) {
        if (t.goal) return t.goal;
        var d = t.created_at ? new Date(t.created_at) : null;
        return 'Thread' + (d && !isNaN(d) ? ' vom ' + d.toLocaleDateString('de-CH') : '');
    }
    function orchOf(key) {
        var open = threads.filter(function (t) { return t.project === key && t.kind === 'orch' && !ENDED[t.state]; });
        if (open.length) return open[0];
        var any = threads.filter(function (t) { return t.project === key && t.kind === 'orch'; });
        return any.length ? any[0] : null;
    }
    function projectName(key) {
        var p = projects.filter(function (x) { return x.key === key; })[0];
        return p ? p.name : '';
    }

    // -- the list of chats -----------------------------------------------------------------------------------
    function drawSide() {
        var nav = $('[data-chat-projects]');
        nav.textContent = '';
        var live = projects.filter(function (p) { return p.status !== 'archived'; });
        if (!live.length) return;
        nav.appendChild(el('div', 'Chats', 'chat-list-label'));
        live.forEach(function (p) {
            var mine = threads.filter(function (t) { return t.project === p.key; });
            var b = el('button', null, 'chat-item');
            b.type = 'button';
            var name = el('span', p.name, 'chat-item-title'); name.setAttribute('dir', 'auto');
            b.appendChild(name);
            if (mine.some(needsYou)) b.appendChild(el('span', null, 'chat-dot'));
            else if (mine.some(function (t) { return t.state === 'running' || t.state === 'queued'; })) b.appendChild(el('span', null, 'chat-dot chat-dot-run'));
            var open = cur && cur.project === p.key;
            if (open && (cur.draft || cur.kind === 'orch')) b.setAttribute('aria-current', 'true');
            b.addEventListener('click', function () { openProject(p.key); });
            nav.appendChild(b);
            var subs = mine.filter(function (t) { return t.kind !== 'orch'; });
            if (open && subs.length) {
                var sub = el('div', null, 'chat-sub');
                subs.forEach(function (t) {
                    var s = el('button', null, 'chat-item');
                    s.type = 'button';
                    var n = el('span', title(t), 'chat-item-title'); n.setAttribute('dir', 'auto');
                    s.appendChild(n);
                    if (needsYou(t)) s.appendChild(el('span', null, 'chat-dot'));
                    if (cur.id === t.id) s.setAttribute('aria-current', 'true');
                    s.addEventListener('click', function () { openThread(t.id); });
                    sub.appendChild(s);
                });
                nav.appendChild(sub);
            }
        });
    }

    function loadProjects() {
        return call('GET', projectsApi).then(function (r) {
            if (r.status === 200) { projects = r.data.projects || []; say('[data-chat-side-error]', ''); }
            else say('[data-chat-side-error]', r.data.text || 'Die Chats sind gerade nicht lesbar.');
            drawSide();
        });
    }
    function pollList() {
        clearTimeout(listTimer);
        return call('GET', chatApi, null, listTag).then(function (r) {
            if (r.status === 200) { listTag = r.etag; threads = r.data.threads || []; drawSide(); }
        }).then(scheduleList, scheduleList);
    }
    function scheduleList() { clearTimeout(listTimer); listTimer = setTimeout(pollList, document.hidden ? 60000 : 5000); }

    // -- model and effort, inside the input (admins only; Siran, 10 Dec 2026) --------------------------------
    var modelSel = $('[data-chat-model]'), effortSel = $('[data-chat-effort]');
    function modelLabel(m) {
        var id = String(m.label || m.model || m.key).replace(/^MODEL-anthropic-/, '').replace(/^claude-/, '');
        return id.replace(/-(\d+)-(\d+)$/, ' $1.$2').replace(/^./, function (c) { return c.toUpperCase(); });
    }
    function fillEfforts(key, chosen) {
        effortSel.textContent = '';
        var m = models.filter(function (x) { return x.key === key; })[0];
        var efforts = (m && m.efforts) || [];
        show(effortSel, isAdmin && efforts.length > 0);
        efforts.forEach(function (e) {
            var o = el('option', e); o.value = e;
            if (e === (chosen || (m && m.default_effort))) o.selected = true;
            effortSel.appendChild(o);
        });
    }
    function loadModels() {
        if (!isAdmin) return;
        call('GET', modelsApi).then(function (r) {
            if (r.status !== 200) return;
            models = r.data.models || [];
            modelSel.textContent = '';
            models.forEach(function (m) {
                var o = el('option', modelLabel(m)); o.value = m.key;
                if (m.is_default) o.selected = true;
                modelSel.appendChild(o);
            });
            show(modelSel, models.length > 0);
            fillEfforts(modelSel.value);
        });
    }
    function syncModel(t) {
        if (!isAdmin || !models.length || !t || !t.model) return;
        if (document.activeElement === modelSel || document.activeElement === effortSel) return;
        if (models.some(function (m) { return m.key === t.model; })) { modelSel.value = t.model; fillEfforts(t.model, t.effort); }
    }
    function patchModel(failText) {
        if (!cur || cur.draft) return;
        call('PATCH', cUrl(cur.id, '/model'), { model: modelSel.value, effort: effortSel.value || undefined }).then(function (r) {
            say('[data-chat-error]', r.status === 200 ? '' : (r.data.text || failText));
        });
    }
    modelSel.addEventListener('change', function () { fillEfforts(modelSel.value); patchModel('Das Modell wurde nicht gewechselt.'); });
    effortSel.addEventListener('change', function () { patchModel('Die Denkstufe wurde nicht gewechselt.'); });

    // -- the conversation ------------------------------------------------------------------------------------
    var main = $('[data-chat-main]'), log = $('[data-chat-log]'), card = $('[data-chat-card]');
    var composer = $('[data-chat-composer]'), text = $('[data-chat-text]'), hint = $('[data-chat-hint]');
    var scroller = $('[data-chat-scroll]');

    function remember() {
        var q = new URLSearchParams();
        if (cur && cur.id) q.set('thread', cur.id);
        else if (cur && cur.project) q.set('project', cur.project);
        history.replaceState(null, '', location.pathname + (q.toString() ? '?' + q.toString() : '') + location.hash);
    }
    function reset(isNew) {
        main.classList.toggle('chat-is-new', !!isNew);
        show($('[data-chat-empty]'), !!isNew); show(log, !isNew); show($('[data-chat-head]'), !isNew);
        show($('[data-chat-panel]'), false); $('[data-chat-panel]').open = false;
        say('[data-chat-error]', '');
        log.textContent = ''; card.textContent = ''; show(card, false); card.removeAttribute('data-q');
        $('[data-chat-checklist]').textContent = ''; $('[data-chat-cost]').textContent = '';
        $('[data-chat-reads]').open = false;
        show($('[data-chat-stop]'), false);
        setComposer(true, '');
    }
    function openNew() {
        clearTimeout(openTimer);
        cur = { project: null, kind: 'orch', draft: true };
        reset(true); remember(); drawSide();
        text.focus();
    }
    function openProject(key) {
        var existing = orchOf(key);
        if (existing) return openThread(existing.id);
        clearTimeout(openTimer);
        cur = { project: key, kind: 'orch', draft: true };
        reset(false);
        $('[data-chat-title]').textContent = projectName(key);
        $('[data-chat-state]').textContent = '';
        remember(); drawSide();
        text.focus();
    }
    function openThread(id) {
        clearTimeout(openTimer);
        cur = { id: id, tag: null, steps: -1, card: null, kind: null };
        reset(false);
        remember(); drawSide();
        refreshOpen();
    }
    function scheduleOpen() {
        clearTimeout(openTimer);
        if (!cur || cur.draft) return;
        openTimer = setTimeout(refreshOpen, document.hidden ? 60000 : 3000);
    }
    function refreshOpen() {
        var mine = cur;
        if (!mine || mine.draft) return;
        call('GET', tUrl(mine.id), null, mine.tag).then(function (r) {
            if (cur !== mine) return;
            if (r.status === 304) return;
            if (r.status !== 200) { say('[data-chat-error]', r.data.text || 'Der Chat ist nicht lesbar.'); return; }
            mine.tag = r.etag;
            var t = r.data;
            var first = mine.kind === null;
            mine.kind = t.kind; mine.project = t.project; mine.thread = t;
            if (first) drawSide();
            drawHead(t); drawPanel(t); syncModel(t);
            if (t.steps !== mine.steps) { mine.steps = t.steps; loadTranscript(); } else drawPending(t);
            drawCard(t);
        }).then(scheduleOpen, scheduleOpen);
    }
    function drawHead(t) {
        $('[data-chat-title]').textContent = t.kind === 'orch' ? projectName(t.project) : title(t);
        $('[data-chat-state]').textContent = (STATES[t.state] || '') + (t.end_reason ? ' · ' + t.end_reason : '');
        var running = t.state === 'running' || t.state === 'queued';
        show($('[data-chat-stop]'), running);
        show($('[data-chat-send]'), !running);
    }
    function drawPanel(t) {
        var ol = $('[data-chat-checklist]'); ol.textContent = '';
        (t.checklist || []).forEach(function (c) {
            var li = el('li', c.text, 'ki-step ki-step-' + c.state); li.setAttribute('dir', 'auto');
            if (c.state === 'current') li.setAttribute('aria-current', 'step');
            ol.appendChild(li);
        });
        var used = (t.models_used || []).map(function (m) { return m.model; }).join(', ');
        $('[data-chat-cost]').textContent = t.steps + ' Schritte · CHF ' + Number(t.spent_chf || 0).toFixed(2) +
            (used ? ' · ' + used : (t.model ? ' · ' + t.model : ''));
        show($('[data-chat-panel]'), true);
    }

    function bubble(who, value, note) {
        var li = el('li', null, 'chat-msg chat-msg-' + who);
        if (who === 'model') {
            var div = el('div', null, 'chat-md'); div.setAttribute('dir', 'auto');
            div.innerHTML = window.KnovasMarkdown.render(value || '');    // escaped first in markdown.js
            Array.prototype.forEach.call(div.querySelectorAll('a'), function (a) {
                try { a.after(document.createTextNode(' (' + new URL(a.href).host + ')')); } catch (e) { /* keep */ }
            });
            li.appendChild(div);
        } else {
            var p = el('p', value); p.setAttribute('dir', 'auto'); li.appendChild(p);
        }
        if (note) li.appendChild(el('p', note, 'chat-msg-note'));
        return li;
    }
    function toBottom() { scroller.scrollTop = scroller.scrollHeight; }
    function loadTranscript() {
        var mine = cur;
        call('GET', tUrl(mine.id, '/transcript')).then(function (r) {
            if (cur !== mine || r.status !== 200) return;
            log.textContent = '';
            if (mine.thread && mine.thread.goal && mine.kind === 'task') log.appendChild(bubble('person', mine.thread.goal, 'Ziel'));
            (r.data.steps || []).forEach(function (s) {
                if (s.kind === 'user_message') {
                    log.appendChild(bubble(s.from === 'person' ? 'person' : 'orch', s.text,
                                           s.from === 'person' ? null : 'vom Projekt-Chat'));
                } else if (s.kind === 'model_turn') {
                    if (s.text) log.appendChild(bubble('model', s.text));
                    if ((s.tools || []).length) log.appendChild(el('li', 'liest im Brain: ' + s.tools.join(', '), 'chat-tool'));
                } else if (s.kind === 'tool_result') {
                    var bad = (s.results || []).filter(function (x) { return x.is_error; });
                    if (bad.length) log.appendChild(el('li', bad.map(function (x) { return x.tool; }).join(', ') +
                        ': ohne Ergebnis', 'chat-tool chat-tool-error'));
                }
            });
            drawPending(mine.thread);
            toBottom();
        });
    }
    function drawPending(t) {
        Array.prototype.forEach.call(log.querySelectorAll('.chat-pending'), function (n) { n.remove(); });
        if (!t) return;
        (t.messages || []).forEach(function (m) {
            var li = bubble('person', m.text, m.status === 'discarded' ? 'nicht mehr gelesen' : null);
            li.classList.add('chat-pending');
            log.appendChild(li);
        });
        if (t.state === 'running' || t.state === 'queued') {
            log.appendChild(el('li', t.state === 'running' ? 'denkt …' : 'startet …', 'chat-pending chat-typing'));
            toBottom();
        }
    }

    function setComposer(on, why) {
        text.disabled = !on; $('[data-chat-send]').disabled = !on;
        hint.textContent = why || '';
    }
    function drawCard(t) {
        var q = cardOf(t);
        if (ENDED[t.state]) setComposer(false, 'Beendet. Starten Sie einen neuen Chat.');
        else if (q && q.kind !== 'message') setComposer(false, 'Bitte zuerst die Frage oben beantworten.');
        else setComposer(true, '');
        cur.card = q;
        if (!q || q.kind === 'message') { card.textContent = ''; show(card, false); card.removeAttribute('data-q'); return; }
        if (card.getAttribute('data-q') === q.question_id) return;      // the person may be typing in a form
        card.textContent = ''; card.setAttribute('data-q', q.question_id); show(card, true);
        var mine = cur, sending = false;
        window.KnovasCards.render(q, card, function (extra) {
            if (sending) return;
            sending = true;
            var body = { question_id: q.question_id };
            Object.keys(extra).forEach(function (k) { body[k] = extra[k]; });
            Array.prototype.forEach.call(card.querySelectorAll('button, input, select, textarea'), function (n) { n.disabled = true; });
            call('POST', tUrl(mine.id, '/answer'), body).then(function (r) {
                sending = false;
                if (r.status !== 200 && r.status !== 202) say('[data-chat-error]', r.data.text || 'Die Antwort wurde nicht angenommen.');
                else say('[data-chat-error]', (r.data.write && r.data.write.text) || '');   // E15: what was written
                card.removeAttribute('data-q'); mine.tag = null; refreshOpen(); listTag = null; pollList();
            });
        });
        toBottom();
    }

    function nameFrom(value) {
        var words = value.replace(/\s+/g, ' ').trim().split(' ').slice(0, 7).join(' ');
        return (words.length > 60 ? words.slice(0, 60) + '…' : words) || 'Neuer Chat';
    }
    function ensureProject(mine, value) {
        if (mine.project) return Promise.resolve(true);
        return call('POST', projectsApi, { name: mine.name || nameFrom(value) }).then(function (r) {
            if (r.status !== 201) { say('[data-chat-error]', r.data.text || 'Der Chat wurde nicht angelegt.'); return false; }
            projects.unshift(r.data);
            mine.project = r.data.key;
            drawSide();
            return true;
        });
    }
    function send(value, retried) {
        var mine = cur;
        if (mine.draft) {
            return ensureProject(mine, value).then(function (ok) {
                if (!ok) return false;
                var body = { project: mine.project, kind: 'orch', goal: (mine.preamble ? mine.preamble + '\n\n' : '') + value };
                if (isAdmin && modelSel.value) { body.model = modelSel.value; if (effortSel.value) body.effort = effortSel.value; }
                return call('POST', chatApi, body).then(function (r) {
                    if (r.status === 201) { listTag = null; pollList(); openThread(r.data.id); return true; }
                    if (r.data.reason === 'orchestrator_exists') { listTag = null; pollList().then(function () { openProject(mine.project); }); }
                    say('[data-chat-error]', r.data.text || 'Der Chat wurde nicht gestartet.');
                    return false;
                });
            });
        }
        var q = mine.card;
        var seen = q && q.kind === 'message' ? q.question_id : null;
        return call('POST', cUrl(mine.id, '/messages'), { text: value, seen_question_id: seen }).then(function (r) {
            if (r.status === 202 || r.status === 200) { say('[data-chat-error]', ''); mine.tag = null; refreshOpen(); listTag = null; return true; }
            if (r.data.reason === 'question_changed' && !retried) {     // the turn moved on while typing: once more
                return call('GET', tUrl(mine.id)).then(function (g) {
                    if (g.status === 200) { mine.thread = g.data; mine.card = cardOf(g.data); }
                    return send(value, true);
                });
            }
            say('[data-chat-error]', r.data.text || 'Die Nachricht wurde nicht gesendet.');
            return false;
        });
    }
    function grow() { text.style.height = 'auto'; text.style.height = Math.min(text.scrollHeight, 224) + 'px'; }
    text.addEventListener('input', grow);
    composer.addEventListener('submit', function (ev) {
        ev.preventDefault();
        var value = text.value.trim();
        if (!value) return;
        if (!cur) openNew();
        setComposer(false, 'wird gesendet …');
        send(value).then(function (ok) {
            if (ok) { text.value = ''; grow(); }
            if (cur && cur.thread) drawCard(cur.thread); else setComposer(true, '');
            text.focus();
        });
    });
    text.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) {
            ev.preventDefault();
            composer.requestSubmit ? composer.requestSubmit() : composer.dispatchEvent(new Event('submit'));
        }
    });
    $('[data-chat-new]').addEventListener('click', openNew);
    $('[data-chat-stop]').addEventListener('click', function () {
        if (!cur || cur.draft) return;
        call('POST', tUrl(cur.id, '/stop'), {}).then(function () { cur.tag = null; refreshOpen(); listTag = null; pollList(); });
    });
    $('[data-chat-reads]').addEventListener('toggle', function () {
        if (!this.open || !cur || cur.draft) return;
        var mine = cur;
        call('GET', tUrl(mine.id, '/reads')).then(function (r) {
            if (cur !== mine) return;
            var ul = $('[data-chat-reads-list]'); ul.textContent = '';
            var note = $('[data-chat-reads-note]');
            if (r.status !== 200) { note.textContent = 'Nicht lesbar.'; return; }
            (r.data.named || []).forEach(function (n) { var li = el('li', n.name); li.setAttribute('dir', 'auto'); ul.appendChild(li); });
            var parts = [r.data.calls + ' Abfragen'];
            if (r.data.hidden) parts.push(r.data.hidden + ' Knoten, die Sie nicht sehen dürfen oder die nicht mehr da sind');
            note.textContent = parts.join(' · ');
        });
    });

    // The shell (shell.js) opens a chat by its name: «Brain Builder» is the Begleiter's chat. An existing project of
    // that name opens; otherwise a draft that gets the name when the first message is sent.
    window.KnovasChat = {
        openNamed: function (name, hint) {
            var p = projects.filter(function (x) { return x.name === name && x.status !== 'archived'; })[0];
            if (p) return openProject(p.key);
            openNew();
            cur.name = name;
            cur.preamble = name === 'Brain Builder' ? 'Brain Builder: Datenflüsse, Datenzugriff, Personen und Agenten dieses Mandanten. Ändere nichts ohne meine Bestätigung.' : '';
            main.classList.remove('chat-is-new'); show($('[data-chat-empty]'), false); show($('[data-chat-head]'), true);
            $('[data-chat-title]').textContent = name;
            if (hint) text.placeholder = hint;
        },
        // A new chat about something brought in from elsewhere (an e-mail in the Posteingang): the preamble goes with
        // the first message, the prefill stands in the box for the person to change and send.
        compose: function (name, preamble, prefill, shown) {
            openNew();
            cur.name = name; cur.preamble = preamble || '';
            main.classList.remove('chat-is-new'); show($('[data-chat-empty]'), false); show($('[data-chat-head]'), true);
            if (shown) {
                var att = document.createElement('details'); att.className = 'chat-attached'; att.open = true;
                var sum = document.createElement('summary'); sum.textContent = shown.title; att.appendChild(sum);
                var pre = document.createElement('div'); pre.className = 'chat-attached-body'; pre.textContent = shown.body; att.appendChild(pre);
                log.appendChild(att); show(log, true);
            }
            $('[data-chat-title]').textContent = name;
            text.value = prefill || ''; grow(); text.focus();
        },
        openNew: openNew
    };
    $('[data-chat-new]').addEventListener('click', function () { text.placeholder = 'Nachricht an Knovas …'; });

    document.addEventListener('visibilitychange', function () { if (!document.hidden) { pollList(); if (cur && !cur.draft) refreshOpen(); } });
    loadModels();
    openNew();
    loadProjects().then(pollList).then(function () {
        var q = new URLSearchParams(location.search);
        if (q.get('thread')) openThread(q.get('thread'));
        else if (q.get('project')) openProject(q.get('project'));
    });
})();
