/* «KI-Chat» (SS-1242 E11 M1: C7 shell, C8 projects, C9 wiring, C10 cards and panel; web_interface/chat_routes.py).
 *
 * Left: the person's projects (GET /chat/api/projects), each with its pinned «Projekt-Chat» (the open thread of kind
 * orch) and its threads grouped «Braucht dich» (a card to answer), «Du bist dran» (the turn card), «Läuft», «Beendet».
 * Middle: the open chat. The transcript (/ki-threads/api/threads/<id>/transcript) gives the person's delivered
 * messages and the model's turns; the thread (…/<id>) gives the state, the open card and the messages not read yet.
 * A message goes to POST /chat/api/threads/<id>/messages with the turn card it answers (seen_question_id); a
 * question_changed answer re-reads and sends once more to the new turn (E8 O8). Any other card is answered on the
 * card (ki_cards.js), never by a message. A new chat or project chat is started with its first message.
 * Polling: the list every 5 s and the open thread every 3 s with If-None-Match (304 when nothing changed); 60 s while
 * the tab is hidden. Model text goes through KnovasMarkdown (escapes first); everything else is textContent.
 *
 * Status and artifacts (Siran, 12 Dec 2026): every thread is active, waiting or completed (``status`` from the
 * Agents service; the orchestrator may mark a waiting thread). Threads save Markdown artifacts, listed apart from the
 * threads under each project («Artefakte») and beside the open thread; one opens in the middle with a preview, an
 * editor with live preview (saved as a new version, refused when someone saved in between) and a download.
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
    var artifactsApi = root.getAttribute('data-artifacts-api');
    var $ = function (sel) { return root.querySelector(sel); };
    var el = window.KnovasCards.el;

    var STATES = { queued: 'wartet auf Start', running: 'denkt …', waiting: 'wartet auf Sie', done: 'fertig',
                   failed: 'abgebrochen', stopped: 'angehalten' };
    var ENDED = { done: 1, failed: 1, stopped: 1 };
    var GROUPS = [['waiting', 'Wartet auf Sie'], ['active', 'Aktiv'], ['completed', 'Erledigt']];
    var STATUS = { active: 'aktiv', waiting: 'wartet', completed: 'erledigt' };

    var projects = [], threads = [], listTag = null, models = [];
    var artifacts = [], artTag = null, artTimer = null, art = null;    // art: the open artifact
    // cur: the open chat. {id, project, kind, draft: bool, tag, steps, card}
    var cur = null, listTimer = null, openTimer = null, filter = '';
    var collapsed = {};

    function show(node, on) { if (node) node.hidden = !on; }
    function say(sel, text) { var n = $(sel); if (n) { n.textContent = text || ''; show(n, !!text); } }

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

    // -- grouping and titles -----------------------------------------------------------------------------------
    function cardOf(t) { return t && t.state === 'waiting' ? t.open_question : null; }
    function group(t) {
        if (ENDED[t.state]) return 'end';
        var q = cardOf(t);
        if (q) return q.kind === 'message' ? 'turn' : 'need';
        return 'run';
    }
    function statusOf(t) {
        return t.status || (ENDED[t.state] ? 'completed' : t.state === 'waiting' ? 'waiting' : 'active');
    }
    function meta(t) {
        var s = statusOf(t), q = cardOf(t);
        if (s === 'waiting' && q) return q.kind === 'message' ? 'Sie sind dran' : 'Frage offen';
        if (s === 'completed' && !ENDED[t.state]) return 'erledigt (Projekt-Chat)';
        return s === 'active' ? (STATES[t.state] || t.state) : STATUS[s];
    }
    function md(node, value) {
        node.innerHTML = window.KnovasMarkdown.render(value || '');    // escaped first in markdown.js
        Array.prototype.forEach.call(node.querySelectorAll('a'), function (a) {
            try { a.after(document.createTextNode(' (' + new URL(a.href).host + ')')); } catch (e) { /* keep */ }
        });
    }
    function title(t) {
        if (t.kind === 'orch') return 'Projekt-Chat';
        if (t.goal) return t.goal;
        var d = t.created_at ? new Date(t.created_at) : null;
        return 'Chat' + (d && !isNaN(d) ? ' vom ' + d.toLocaleDateString('de-CH') + ' ' +
            d.toLocaleTimeString('de-CH', { hour: '2-digit', minute: '2-digit' }) : '');
    }
    function orchOf(key) {
        var open = threads.filter(function (t) { return t.project === key && t.kind === 'orch' && !ENDED[t.state]; });
        if (open.length) return open[0];
        var any = threads.filter(function (t) { return t.project === key && t.kind === 'orch'; });
        return any.length ? any[0] : null;
    }

    // -- the sidebar (C7, C8) ----------------------------------------------------------------------------------
    function drawSide() {
        var nav = $('[data-chat-projects]');
        nav.textContent = '';
        if (!projects.length) {
            nav.appendChild(el('p', 'Noch kein Projekt. Legen Sie oben eines an.', 'k-muted k-small'));
            return;
        }
        projects.forEach(function (p) {
            if (filter && p.name.toLowerCase().indexOf(filter) < 0 &&
                !threads.some(function (t) { return t.project === p.key && title(t).toLowerCase().indexOf(filter) >= 0; })) return;
            var sec = el('section', null, 'chat-project' + (p.status === 'archived' ? ' chat-archived' : ''));
            var head = el('button', p.name + (p.status === 'archived' ? ' (archiviert)' : ''), 'chat-project-name');
            head.type = 'button';
            head.setAttribute('dir', 'auto');
            head.setAttribute('aria-expanded', collapsed[p.key] ? 'false' : 'true');
            head.addEventListener('click', function () { collapsed[p.key] = !collapsed[p.key]; drawSide(); });
            sec.appendChild(head);
            if (!collapsed[p.key]) {
                var ul = el('ul', null, 'chat-items');
                var orch = orchOf(p.key);
                ul.appendChild(item(orch ? orch : { project: p.key, kind: 'orch', draft: true }, 'chat-pinned'));
                var mine = threads.filter(function (t) { return t.project === p.key && t !== orch; });
                GROUPS.forEach(function (g) {
                    var inG = mine.filter(function (t) {
                        return statusOf(t) === g[0] && (!filter || title(t).toLowerCase().indexOf(filter) >= 0);
                    });
                    if (!inG.length) return;
                    ul.appendChild(el('li', g[1] + ' (' + inG.length + ')', 'chat-group chat-group-' + g[0]));
                    inG.forEach(function (t) { ul.appendChild(item(t)); });
                });
                var arts = artifacts.filter(function (a) { return a.project_key === p.key; });
                if (arts.length) {
                    ul.appendChild(el('li', 'Artefakte (' + arts.length + ')', 'chat-group chat-group-art'));
                    arts.forEach(function (a) { ul.appendChild(artItem(a)); });
                }
                if (p.status !== 'archived') {
                    var add = el('li');
                    var b = el('button', '+ Neuer Chat', 'chat-item chat-add');
                    b.type = 'button';
                    b.addEventListener('click', function () { openDraft(p.key, 'chat'); });
                    add.appendChild(b);
                    ul.appendChild(add);
                }
                sec.appendChild(ul);
            }
            nav.appendChild(sec);
        });
    }
    function item(t, extra) {
        var li = el('li');
        var b = el('button', null, 'chat-item chat-' + (t.draft ? 'draft' : group(t)) + (extra ? ' ' + extra : ''));
        b.type = 'button';
        var name = el('span', t.draft ? 'Projekt-Chat (neu)' : title(t), 'chat-item-title');
        name.setAttribute('dir', 'auto');
        b.appendChild(name);
        if (!t.draft) b.appendChild(el('span', meta(t), 'chat-item-meta k-muted k-small'));
        var active = cur && ((t.id && cur.id === t.id) || (t.draft && cur.draft && cur.project === t.project && cur.kind === t.kind));
        if (active) b.setAttribute('aria-current', 'true');
        b.addEventListener('click', function () { t.draft ? openDraft(t.project, t.kind) : openThread(t.id); });
        li.appendChild(b);
        return li;
    }

    function artItem(a) {
        var li = el('li');
        var b = el('button', null, 'chat-item chat-art-item');
        b.type = 'button';
        var name = el('span', '\u{1F4C4} ' + a.title, 'chat-item-title');
        name.setAttribute('dir', 'auto');
        b.appendChild(name);
        var from = threads.filter(function (t) { return t.id === a.thread_id; })[0];
        b.appendChild(el('span', 'v' + a.version + (from ? ' · ' + title(from) : ''), 'chat-item-meta k-muted k-small'));
        if (art && art.id === a.id) b.setAttribute('aria-current', 'true');
        b.addEventListener('click', function () { openArtifact(a.id); });
        li.appendChild(b);
        return li;
    }
    function pollArtifacts() {
        clearTimeout(artTimer);
        return call('GET', artifactsApi, null, artTag).then(function (r) {
            if (r.status === 200) {
                artTag = r.etag; artifacts = r.data.artifacts || [];
                drawSide(); if (cur && cur.thread) drawThreadArtifacts(cur.thread);
                if (art && !art.dirty) {
                    var mine = artifacts.filter(function (a) { return a.id === art.id; })[0];
                    if (mine && mine.version !== art.version) openArtifact(art.id);    // the thread saved a new one
                }
            }
        }).then(scheduleArtifacts, scheduleArtifacts);
    }
    function scheduleArtifacts() {
        clearTimeout(artTimer); artTimer = setTimeout(pollArtifacts, document.hidden ? 60000 : 15000);
    }

    function loadProjects() {
        return call('GET', projectsApi).then(function (r) {
            if (r.status === 200) { projects = r.data.projects || []; say('[data-chat-side-error]', ''); }
            else say('[data-chat-side-error]', r.data.text || 'Die Projekte sind gerade nicht lesbar.');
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

    var form = $('[data-chat-project-form]');
    $('[data-chat-new-project]').addEventListener('click', function () { show(form, true); form.elements.name.focus(); });
    $('[data-chat-project-cancel]').addEventListener('click', function () { form.reset(); show(form, false); });
    form.addEventListener('submit', function (ev) {
        ev.preventDefault();
        var btn = form.querySelector('button[type=submit]');
        btn.disabled = true;
        call('POST', projectsApi, { name: form.elements.name.value }).then(function (r) {
            btn.disabled = false;
            if (r.status !== 201) { say('[data-chat-side-error]', r.data.text || 'Das Projekt wurde nicht angelegt.'); return; }
            form.reset(); show(form, false); say('[data-chat-side-error]', '');
            projects.unshift(r.data);
            drawSide();
            openDraft(r.data.key, 'orch');
        });
    });
    $('[data-chat-filter]').addEventListener('input', function () { filter = this.value.trim().toLowerCase(); drawSide(); });

    // -- models (admins only; Siran, 10 Dec 2026) --------------------------------------------------------------
    var modelSel = $('[data-chat-model]'), effortSel = $('[data-chat-effort]');
    function fillEfforts(key, chosen) {
        effortSel.textContent = '';
        var m = models.filter(function (x) { return x.key === key; })[0];
        var efforts = (m && m.efforts) || [];
        show($('[data-chat-effort-box]'), isAdmin && efforts.length > 0);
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
                var o = el('option', (m.label || m.model || m.key) + (m.is_default ? ' (Standard)' : '')); o.value = m.key;
                if (m.is_default) o.selected = true;
                modelSel.appendChild(o);
            });
            show($('[data-chat-model-box]'), models.length > 0);
            fillEfforts(modelSel.value);
        });
    }
    function syncModel(t) {
        if (!isAdmin || !models.length || !t || !t.model) return;
        if (document.activeElement === modelSel || document.activeElement === effortSel) return;
        if (models.some(function (m) { return m.key === t.model; })) { modelSel.value = t.model; fillEfforts(t.model, t.effort); }
    }
    function changeModel() {
        fillEfforts(modelSel.value);
        if (!cur || cur.draft) return;
        call('PATCH', cUrl(cur.id, '/model'), { model: modelSel.value, effort: effortSel.value || undefined }).then(function (r) {
            say('[data-chat-error]', r.status === 200 ? '' : (r.data.text || 'Das Modell wurde nicht gewechselt.'));
        });
    }
    modelSel.addEventListener('change', changeModel);
    effortSel.addEventListener('change', function () {
        if (!cur || cur.draft) return;
        call('PATCH', cUrl(cur.id, '/model'), { model: modelSel.value, effort: effortSel.value }).then(function (r) {
            say('[data-chat-error]', r.status === 200 ? '' : (r.data.text || 'Die Denkstufe wurde nicht gewechselt.'));
        });
    });

    // -- the pane (C7, C9, C10) --------------------------------------------------------------------------------
    var log = $('[data-chat-log]'), card = $('[data-chat-card]'), composer = $('[data-chat-composer]');
    var text = $('[data-chat-text]'), hint = $('[data-chat-hint]');

    function remember() {
        var q = new URLSearchParams();
        if (cur && cur.id) q.set('thread', cur.id);
        else if (cur) { q.set('project', cur.project); q.set('neu', cur.kind); }
        history.replaceState(null, '', location.pathname + (q.toString() ? '?' + q.toString() : ''));
    }
    function openPane() {
        closeArtifact(true);
        show($('[data-chat-empty]'), false); show(log, true); show(composer, true); show($('[data-chat-panel]'), !cur.draft);
        say('[data-chat-error]', '');
        log.textContent = ''; card.textContent = ''; show(card, false); card.removeAttribute('data-q');
        $('[data-chat-checklist]').textContent = ''; $('[data-chat-cost]').textContent = '';
        $('[data-chat-reads]').open = false;
        remember(); drawSide();
    }
    function openDraft(project, kind) {
        clearTimeout(openTimer);
        if (kind === 'orch') { var existing = orchOf(project); if (existing && !ENDED[existing.state]) return openThread(existing.id); }
        cur = { project: project, kind: kind, draft: true };
        openPane();
        var p = projects.filter(function (x) { return x.key === project; })[0];
        $('[data-chat-title]').textContent = (kind === 'orch' ? 'Projekt-Chat' : 'Neuer Chat') + (p ? ' · ' + p.name : '');
        $('[data-chat-state]').textContent = kind === 'orch'
            ? 'Der Projekt-Chat plant mit Ihnen, startet Threads und fasst ihre Ergebnisse zusammen.'
            : 'Ein Chat in diesem Projekt. Er liest im Brain und nennt seine Quellen.';
        var sel = $('[data-chat-new-kind]'); show(sel, kind !== 'orch'); sel.value = '';
        show($('[data-chat-stop]'), false);
        setComposer(true, kind === 'task' ? 'Beschreiben Sie das Ziel der Aufgabe. Der Thread arbeitet es ab und meldet sich.' : '');
        text.focus();
    }
    function openThread(id) {
        clearTimeout(openTimer);
        cur = { id: id, tag: null, steps: -1, card: null, kind: null };
        openPane();
        show($('[data-chat-new-kind]'), false);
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
            mine.kind = t.kind; mine.project = t.project; mine.thread = t;
            drawHead(t); drawPanel(t); syncModel(t);
            if (t.steps !== mine.steps) { mine.steps = t.steps; loadTranscript(); } else drawPending(t);
            drawCard(t);
        }).then(scheduleOpen, scheduleOpen);
    }
    function drawHead(t) {
        var p = projects.filter(function (x) { return x.key === t.project; })[0];
        $('[data-chat-title]').textContent = title(t) + (p ? ' · ' + p.name : '');
        var state = STATES[t.state] || t.state;
        if (t.end_reason) state += ' · ' + t.end_reason;
        $('[data-chat-state]').textContent = state;
        var badge = $('[data-chat-status]'), st = statusOf(t);
        badge.textContent = STATUS[st] || st; badge.className = 'chat-status chat-status-' + st; show(badge, true);
        show($('[data-chat-stop]'), !ENDED[t.state]);
    }
    function drawThreadArtifacts(t) {
        var ul = $('[data-chat-thread-artifacts]'); ul.textContent = '';
        var mine = artifacts.filter(function (a) { return a.thread_id === t.id; });
        if (!mine.length) ul.appendChild(el('li', 'Noch keine.', 'k-muted k-small'));
        mine.forEach(function (a) {
            var li = el('li'), b = el('button', a.title + ' (v' + a.version + ')', 'chat-linkish');
            b.type = 'button'; b.setAttribute('dir', 'auto');
            b.addEventListener('click', function () { openArtifact(a.id); });
            li.appendChild(b); ul.appendChild(li);
        });
    }
    function drawPanel(t) {
        drawThreadArtifacts(t);
        var ol = $('[data-chat-checklist]'); ol.textContent = '';
        (t.checklist || []).forEach(function (c) {
            var li = el('li', c.text, 'ki-step ki-step-' + c.state); li.setAttribute('dir', 'auto');
            if (c.state === 'current') li.setAttribute('aria-current', 'step');
            ol.appendChild(li);
        });
        if (!(t.checklist || []).length) ol.appendChild(el('li', 'Keine Schritte.', 'k-muted'));
        var used = (t.models_used || []).map(function (m) { return m.model; }).join(', ');
        $('[data-chat-cost]').textContent = t.steps + ' Schritte · CHF ' + Number(t.spent_chf || 0).toFixed(2) +
            ' von ' + Number(t.budget_chf || 0).toFixed(2) + (used ? ' · ' + used : (t.model ? ' · ' + t.model : ''));
    }

    function bubble(who, textValue, note) {
        var li = el('li', null, 'chat-msg chat-msg-' + who);
        if (who === 'model') {
            var div = el('div', null, 'chat-md'); div.setAttribute('dir', 'auto');
            md(div, textValue);
            li.appendChild(div);
        } else {
            var p = el('p', textValue); p.setAttribute('dir', 'auto'); li.appendChild(p);
        }
        if (note) li.appendChild(el('p', note, 'chat-msg-note k-muted k-small'));
        return li;
    }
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
                    (s.tools || []).forEach(function (name) {
                        log.appendChild(el('li', name === 'save_artifact' ? 'speichert ein Artefakt'
                                                                          : 'liest im Brain: ' + name,
                                           'chat-tool k-muted k-small'));
                    });
                } else if (s.kind === 'tool_result') {
                    var bad = (s.results || []).filter(function (x) { return x.is_error; });
                    if (bad.length) log.appendChild(el('li', bad.map(function (x) { return x.tool; }).join(', ') +
                        ': ohne Ergebnis', 'chat-tool chat-tool-error k-small'));
                }
            });
            drawPending(mine.thread);
            log.scrollTop = log.scrollHeight;
            log.lastChild && log.lastChild.scrollIntoView && log.lastChild.scrollIntoView({ block: 'end' });
        });
    }
    function drawPending(t) {
        Array.prototype.forEach.call(log.querySelectorAll('.chat-pending'), function (n) { n.remove(); });
        if (!t) return;
        (t.messages || []).forEach(function (m) {
            var li = bubble('person', m.text, m.status === 'discarded' ? 'nicht mehr gelesen' : 'noch nicht gelesen');
            li.classList.add('chat-pending');
            log.appendChild(li);
        });
        if (t.state === 'running' || t.state === 'queued') {
            log.appendChild(el('li', t.state === 'running' ? 'denkt …' : 'startet gleich …', 'chat-pending chat-typing k-muted'));
        }
    }

    function setComposer(on, why) {
        text.disabled = !on; $('[data-chat-send]').disabled = !on;
        hint.textContent = why || '';
    }
    function drawCard(t) {
        var q = cardOf(t);
        if (ENDED[t.state]) setComposer(false, 'Der Chat ist beendet. Weiterführen kommt mit dem nächsten Ausbau; starten Sie sonst einen neuen Chat.');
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
    }

    // -- the artifact view (Siran, 12 Dec 2026) ------------------------------------------------------------------
    var artView = $('[data-art]'), artText = $('[data-art-text]'), artTitle = $('[data-art-title]');
    var artPreview = $('[data-art-preview]'), artSave = $('[data-art-save]'), artBody = $('[data-art-body]');
    function aUrl(id, tail) { return artifactsApi + '/' + encodeURIComponent(id) + (tail || ''); }
    function artMode(mode) {
        var editing = mode === 'edit';
        show(artText, editing); artBody.classList.toggle('chat-art-editing', editing);
        Array.prototype.forEach.call(root.querySelectorAll('[data-art-mode]'), function (b) {
            b.setAttribute('aria-pressed', b.getAttribute('data-art-mode') === mode ? 'true' : 'false');
        });
        if (editing) artText.focus();
    }
    function artDirty(on) { if (art) art.dirty = on; artSave.disabled = !on; }
    function openArtifact(id) {
        if (art && art.dirty && art.id !== id && !window.confirm('Ungespeicherte Änderungen verwerfen?')) return;
        call('GET', aUrl(id)).then(function (r) {
            if (r.status !== 200) { say('[data-chat-side-error]', r.data.text || 'Das Artefakt ist nicht lesbar.'); return; }
            var a = r.data;
            clearTimeout(openTimer);
            var wasEditing = art && art.id === a.id && !artText.hidden;
            art = { id: a.id, version: a.version, thread: a.thread_id, dirty: false };
            show($('.chat-main'), false); show($('[data-chat-panel]'), false); show(artView, true);
            root.classList.add('chat-art-open');
            artTitle.value = a.title; artText.value = a.content; md(artPreview, a.content);
            var from = threads.filter(function (t) { return t.id === a.thread_id; })[0];
            $('[data-art-meta]').textContent = 'Version ' + a.version + ' · ' +
                new Date(a.updated_at).toLocaleString('de-CH') + (from ? ' · aus «' + title(from) + '»' : '');
            show($('[data-art-thread]'), !!a.thread_id);
            $('[data-art-download]').href = aUrl(a.id, '/download');
            say('[data-art-error]', ''); artDirty(false); artMode(wasEditing ? 'edit' : 'preview');
            cur = null;
            var q = new URLSearchParams(); q.set('artefakt', a.id);
            history.replaceState(null, '', location.pathname + '?' + q.toString());
            drawSide();
        });
    }
    function closeArtifact(quiet) {
        if (!art) return true;
        if (!quiet && art.dirty && !window.confirm('Ungespeicherte Änderungen verwerfen?')) return false;
        art = null; show(artView, false); show($('.chat-main'), true); root.classList.remove('chat-art-open');
        return true;
    }
    root.querySelectorAll('[data-art-mode]').forEach(function (b) {
        b.addEventListener('click', function () { artMode(b.getAttribute('data-art-mode')); });
    });
    var previewTimer = null;
    artText.addEventListener('input', function () {
        artDirty(true);
        clearTimeout(previewTimer);
        previewTimer = setTimeout(function () { md(artPreview, artText.value); }, 150);
    });
    artTitle.addEventListener('input', function () { artDirty(true); });
    artText.addEventListener('keydown', function (ev) {
        if ((ev.ctrlKey || ev.metaKey) && ev.key === 's') { ev.preventDefault(); if (!artSave.disabled) artSave.click(); }
    });
    artSave.addEventListener('click', function () {
        if (!art) return;
        var mine = art;
        artSave.disabled = true;
        call('PUT', aUrl(mine.id), { title: artTitle.value, content: artText.value, version: mine.version }).then(function (r) {
            if (r.status !== 200) { say('[data-art-error]', r.data.text || 'Nicht gespeichert.'); artSave.disabled = false; return; }
            mine.version = r.data.version; mine.dirty = false; artTag = null;
            say('[data-art-error]', '');
            $('[data-art-meta]').textContent = 'Version ' + mine.version + ' · gespeichert';
            pollArtifacts();
        });
    });
    $('[data-art-close]').addEventListener('click', function () {
        if (!closeArtifact(false)) return;
        history.replaceState(null, '', location.pathname);
        show($('[data-chat-empty]'), true); show(log, false); show(composer, false); drawSide();
    });
    $('[data-art-thread]').addEventListener('click', function () {
        var from = art && art.thread;
        if (from && closeArtifact(false)) openThread(from);
    });
    window.addEventListener('beforeunload', function (ev) { if (art && art.dirty) { ev.preventDefault(); ev.returnValue = ''; } });

    function send(value, retried) {
        var mine = cur;
        if (mine.draft) {
            var body = { project: mine.project, kind: mine.kind, goal: value };
            if (isAdmin && modelSel.value) { body.model = modelSel.value; if (effortSel.value) body.effort = effortSel.value; }
            return call('POST', chatApi, body).then(function (r) {
                if (r.status === 201) { listTag = null; pollList(); openThread(r.data.id); return true; }
                if (r.data.reason === 'orchestrator_exists') { listTag = null; pollList().then(function () { openDraft(mine.project, 'orch'); }); }
                say('[data-chat-error]', r.data.text || 'Der Chat wurde nicht gestartet.');
                return false;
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
    composer.addEventListener('submit', function (ev) {
        ev.preventDefault();
        var value = text.value.trim();
        if (!value || !cur) return;
        setComposer(false, 'wird gesendet …');
        send(value).then(function (ok) {
            if (ok) text.value = '';
            if (cur && cur.draft) setComposer(true, '');
            else if (cur && cur.thread) drawCard(cur.thread); else setComposer(true, '');
            text.focus();
        });
    });
    text.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); composer.requestSubmit ? composer.requestSubmit() : composer.dispatchEvent(new Event('submit')); }
    });
    $('[data-chat-new-kind]').addEventListener('change', function () { if (this.value && cur) openDraft(cur.project, this.value); });
    $('[data-chat-stop]').addEventListener('click', function () {
        if (!cur || cur.draft || !window.confirm('Diesen Chat wirklich anhalten?')) return;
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

    document.addEventListener('visibilitychange', function () {
        if (!document.hidden) { pollList(); pollArtifacts(); if (cur && !cur.draft) refreshOpen(); }
    });
    loadModels();
    loadProjects().then(pollList).then(pollArtifacts).then(function () {
        var q = new URLSearchParams(location.search);
        if (q.get('artefakt')) openArtifact(q.get('artefakt'));
        else if (q.get('thread')) openThread(q.get('thread'));
        else if (q.get('project')) openDraft(q.get('project'), q.get('neu') === 'chat' || q.get('neu') === 'task' ? q.get('neu') : 'orch');
    });
})();
