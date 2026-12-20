/* «KI-Chat» (SS-1242 E11; web_interface/chat_routes.py). 12 Dec 2026 (Siran: "one orchestrator chat that can spawn
 * independent threads, just like claude"): each person has ONE chat, the orchestrator of their own project MAIN_NAME.
 * The threads it starts are listed under it on the left and as cards in the chat; each opens on its own. A finished
 * orchestrator is followed by a new one in the same project with the next message. Older chats are not listed.
 *
 * Earlier header, still accurate for the mechanics:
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
    // What a queued thread waits for, and why it ended after waiting (agents ``waiting_for`` / ``end_reason``, KB #678).
    // A chat used to show «startet …» with no end while the Brain failed one read (17 Dec 2026).
    var WAITS = { brain_unavailable: 'das Brain antwortet gerade nicht', brain_busy: 'das Brain ist ausgelastet',
                  broker_unavailable: 'der Zugang zum Brain antwortet nicht',
                  tools_unavailable: 'die Werkzeuge antworten nicht' };
    function waitingText(t) {
        var why = t && t.waiting_for && WAITS[t.waiting_for];
        return why ? 'wartet, ' + why + ' …' : null;
    }
    function reasonText(code) { return code ? (WAITS[code] ? WAITS[code] : code) : ''; }

    var MAIN_NAME = 'Knovas-Chat';
    var projects = [], threads = [], listTag = null, models = [];
    function mainProject() {
        return projects.filter(function (p) { return p.name === MAIN_NAME && p.status !== 'archived'; })[0] || null;
    }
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
    // A thread started by the chat asks the chat, not the person (Siran, 13 Dec 2026): the chat answers or asks here.
    // ... except a card only the person may answer (a form, a Brain change, a page, a widget, more budget): the chat is told
    // and the card waits for the person (15 Dec 2026, KB answer_thread refuses these person_only).
    var PERSON_ONLY = { form: 1, confirm_write: 1, widget_preview: 1, page_review: 1, budget: 1 };
    function asksChat(t) { var q = cardOf(t); return !!t.started_by && t.kind !== 'orch' && !(q && PERSON_ONLY[q.kind]); }
    function needsYou(t) { var q = cardOf(t); return !!q && !ENDED[t.state] && !asksChat(t); }
    function title(t) {
        if (t.title) return t.title;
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
        var mp = mainProject();
        var mainBtn = $('[data-chat-new]');
        var onMain = cur && !cur.overview && !cur.artifact && (cur.draft || cur.kind === 'orch');
        if (onMain) mainBtn.setAttribute('aria-current', 'true'); else mainBtn.removeAttribute('aria-current');
        $('[data-chat-restart]').hidden = !(onMain && !cur.draft);
        // The threads of the current conversation; the overview («alle ansehen») shows every thread.
        var conv = mp && !(cur && cur.draft) ? orchOf(mp.key) : null;
        var subs = conv ? threads.filter(function (t) { return t.started_by === conv.id && t.kind !== 'orch'; }) : [];
        var all = el('button', null, 'chat-list-label chat-list-all'); all.type = 'button';
        all.appendChild(el('span', 'Threads'));
        var waiting = subs.filter(needsYou).length;
        all.appendChild(el('span', waiting ? waiting + ' warten auf Sie' : (subs.length ? 'alle ansehen' : 'noch keine'), 'chat-list-all-hint' + (waiting ? ' is-due' : '')));
        if (cur && cur.overview) all.setAttribute('aria-current', 'true');
        all.addEventListener('click', openOverview);
        nav.appendChild(all);
        subs.forEach(function (t) {
            var s = el('button', null, 'chat-item');
            s.type = 'button';
            var n = el('span', title(t), 'chat-item-title'); n.setAttribute('dir', 'auto');
            s.appendChild(n);
            if (needsYou(t)) s.appendChild(el('span', null, 'chat-dot'));
            else if (t.state === 'running' || t.state === 'queued') s.appendChild(el('span', null, 'chat-dot chat-dot-run'));
            else s.appendChild(el('span', t.state === 'done' ? '✓' : t.state === 'failed' ? '!' : '', 'chat-item-end'));
            if (cur && cur.id === t.id) s.setAttribute('aria-current', 'true');
            s.addEventListener('click', function () { openThread(t.id); });
            nav.appendChild(s);
        });
        drawSideArtifacts(nav);
    }
    // -- artifacts (E17, cherry-picked 12 Dec): Markdown files the threads saved; preview, edit as a new version, download
    var artifactsApi = root.getAttribute('data-artifacts-api'), artifacts = [], artTag = null, artTimer = null;
    function mdInto(node, value) { node.innerHTML = window.KnovasMarkdown.render(value || ''); node.classList.add('chat-md'); }
    function myArtifacts() {
        // all of the person's artifacts (the service lists only theirs); the chat project's key changes with
        // «Neu beginnen» and between Platform versions, so filtering by it hid real artifacts (Siran, 13 Dec 2026)
        return artifacts.slice();
    }
    function drawSideArtifacts(nav) {
        var mine = myArtifacts();
        var lab = el('div', null, 'chat-list-label chat-list-all');
        lab.appendChild(el('span', 'Artefakte'));
        if (!mine.length) lab.appendChild(el('span', 'noch keine', 'chat-list-all-hint'));
        nav.appendChild(lab);
        mine.forEach(function (a) {
            var b = el('button', null, 'chat-item chat-art-item'); b.type = 'button';
            b.appendChild(el('span', a.title, 'chat-item-title'));
            b.appendChild(el('span', 'v' + a.version, 'chat-item-end'));
            if (cur && cur.artifact === a.id) b.setAttribute('aria-current', 'true');
            b.addEventListener('click', function () { openArtifact(a.id); });
            nav.appendChild(b);
        });
    }
    function pollArtifacts() {
        clearTimeout(artTimer);
        if (!artifactsApi) return Promise.resolve();
        return call('GET', artifactsApi, null, artTag).then(function (r) {
            if (r.status === 200) {
                artTag = r.etag; artifacts = r.data.artifacts || []; drawSide();
                // the open chat's own artifact cards follow the list (one saved after the log was drawn shows too)
                if (cur && cur.id && !cur.artifact && !cur.overview) {
                    Array.prototype.forEach.call(log.querySelectorAll('.chat-arts'), function (n) { n.remove(); });
                    var pend = log.querySelector('.chat-pending, .chat-threads');
                    var before = log.children.length;
                    threadArtifacts({ id: cur.id });
                    if (pend && log.children.length > before) log.insertBefore(log.lastChild, pend);
                }
            }
        }).then(later, later);
        function later() { artTimer = setTimeout(pollArtifacts, document.hidden ? 60000 : 15000); }
    }
    function threadArtifacts(t) {
        var mine = artifacts.filter(function (a) { return a.thread_id === t.id; });
        if (!mine.length) return;
        var li = el('li', null, 'chat-threads chat-arts');
        mine.forEach(function (a) {
            var b = el('button', null, 'chat-thread-card'); b.type = 'button';
            b.appendChild(el('span', '\u{1F4C4} ' + a.title, 'chat-thread-title'));
            b.appendChild(el('span', 'Artefakt · Version ' + a.version, 'chat-thread-state'));
            b.addEventListener('click', function () { openArtifact(a.id); });
            li.appendChild(b);
        });
        log.appendChild(li);
    }
    function openArtifact(id) {
        if (cur && cur.artifactDirty && !window.confirm('Ungespeicherte Änderungen verwerfen?')) return;
        call('GET', artifactsApi + '/' + encodeURIComponent(id)).then(function (r) {
            if (r.status !== 200) { say('[data-chat-error]', r.data.text || 'Das Artefakt ist nicht lesbar.'); return; }
            var a = r.data;
            clearTimeout(openTimer);
            cur = { artifact: a.id, version: a.version };
            reset(false); show(composer, false);
            $('[data-chat-title]').textContent = a.title;
            var from = threads.filter(function (t) { return t.id === a.thread_id; })[0];
            $('[data-chat-state]').textContent = 'Version ' + a.version + (from ? ' · aus «' + title(from) + '»' : '');
            history.replaceState(null, '', location.pathname + '?artefakt=' + encodeURIComponent(a.id));
            var wrap = el('li', null, 'art-view');
            var bar = el('div', null, 'art-bar');
            var tIn = el('input', null, 'art-title'); tIn.value = a.title; tIn.maxLength = 200; tIn.setAttribute('aria-label', 'Titel');
            var bPrev = el('button', 'Vorschau', 'art-tab'), bEdit = el('button', 'Bearbeiten', 'art-tab');
            var bSave = el('button', 'Speichern', 'art-save'), dl = el('a', 'Herunterladen', 'art-link');
            [bPrev, bEdit, bSave].forEach(function (b) { b.type = 'button'; });
            dl.href = artifactsApi + '/' + encodeURIComponent(a.id) + '/download'; dl.setAttribute('download', '');
            bSave.disabled = true;
            var bDel = el('button', 'Löschen', 'art-link art-delete'); bDel.type = 'button';
            bar.appendChild(tIn); bar.appendChild(bPrev); bar.appendChild(bEdit); bar.appendChild(bSave); bar.appendChild(dl); bar.appendChild(bDel);
            bDel.addEventListener('click', function () {
                if (!window.confirm('Artefakt «' + a.title + '» endgültig löschen?')) return;
                call('DELETE', artifactsApi + '/' + encodeURIComponent(a.id)).then(function (r3) {
                    if (r3.status !== 200) { say('[data-chat-error]', r3.data.text || 'Nicht gelöscht.'); return; }
                    cur.artifactDirty = false; artTag = null;
                    artifacts = artifacts.filter(function (x) { return x.id !== a.id; });
                    if (from) openThread(from.id); else openNew();
                    pollArtifacts();
                });
            });
            if (from) { var back = el('button', 'Zum Thread', 'art-link'); back.type = 'button';
                        back.addEventListener('click', function () { openThread(from.id); }); bar.appendChild(back); }
            var body = el('div', null, 'art-body');
            var ta = el('textarea', null, 'art-text'); ta.value = a.content; ta.hidden = true; ta.maxLength = 200000;
            var pv = el('div', null, 'art-preview'); mdInto(pv, a.content);
            body.appendChild(ta); body.appendChild(pv);
            wrap.appendChild(bar); wrap.appendChild(body); log.appendChild(wrap);
            function mode(edit) { ta.hidden = !edit; body.classList.toggle('art-editing', edit);
                                  bPrev.setAttribute('aria-pressed', String(!edit)); bEdit.setAttribute('aria-pressed', String(edit));
                                  if (edit) ta.focus(); }
            function dirty() { cur.artifactDirty = true; bSave.disabled = false; }
            var timer = null;
            ta.addEventListener('input', function () { dirty(); clearTimeout(timer); timer = setTimeout(function () { mdInto(pv, ta.value); }, 150); });
            tIn.addEventListener('input', dirty);
            ta.addEventListener('keydown', function (ev) { if ((ev.ctrlKey || ev.metaKey) && ev.key === 's') { ev.preventDefault(); if (!bSave.disabled) bSave.click(); } });
            bPrev.addEventListener('click', function () { mode(false); });
            bEdit.addEventListener('click', function () { mode(true); });
            bSave.addEventListener('click', function () {
                var mine = cur; bSave.disabled = true;
                call('PUT', artifactsApi + '/' + encodeURIComponent(a.id), { title: tIn.value, content: ta.value, version: mine.version }).then(function (r2) {
                    if (r2.status !== 200) { say('[data-chat-error]', r2.data.text || 'Nicht gespeichert.'); bSave.disabled = false; return; }
                    mine.version = r2.data.version; mine.artifactDirty = false; artTag = null; say('[data-chat-error]', '');
                    $('[data-chat-title]').textContent = tIn.value;
                    $('[data-chat-state]').textContent = 'Version ' + mine.version + ' · gespeichert';
                    pollArtifacts();
                });
            });
            mode(false);
            drawSide();
        });
    }
    window.addEventListener('beforeunload', function (ev) { if (cur && cur.artifactDirty) { ev.preventDefault(); ev.returnValue = ''; } });

    // -- the overview of all threads (Siran: "an elegant way to see what threads we have") --------------------
    var GROUPS = [
        ['due', 'Warten auf Sie', function (t) { return needsYou(t); }],
        ['run', 'Laufen', function (t) { return !needsYou(t) && (t.state === 'running' || t.state === 'queued' || t.state === 'waiting'); }],
        ['done', 'Fertig', function (t) { return t.state === 'done'; }],
        ['end', 'Abgebrochen oder angehalten', function (t) { return t.state === 'failed' || t.state === 'stopped'; }]
    ];
    function ago(iso) {
        var d = iso ? new Date(iso) : null;
        if (!d || isNaN(d)) return '';
        var m = Math.round((Date.now() - d.getTime()) / 60000);
        if (m < 1) return 'gerade eben';
        if (m < 60) return 'vor ' + m + ' Min.';
        if (m < 1440) return 'vor ' + Math.round(m / 60) + ' Std.';
        return d.toLocaleDateString('de-CH');
    }
    function waitsOn(t) {
        var q = cardOf(t);
        if (q && !ENDED[t.state] && asksChat(t)) return 'Frage an den Knovas-Chat' +
            (q.question ? ': ' + String(q.question).slice(0, 140) : '');
        if (q && !ENDED[t.state]) return (q.kind === 'message' ? 'Wartet auf Ihre Nachricht' : 'Wartet auf Ihre Antwort') +
            (q.question ? ': ' + String(q.question).slice(0, 140) : '');
        if (t.state === 'running') return 'arbeitet …';
        if (t.state === 'queued') return waitingText(t) || 'startet …';
        if (t.state === 'failed') return 'abgebrochen' + (t.end_reason ? ' (' + reasonText(t.end_reason) + ')' : '');
        if (t.state === 'done') return t.verdict === 'rejected' ? 'fertig, vom Chat abgelehnt' : 'fertig';
        return STATES[t.state] || t.state;
    }
    function drawOverview() {
        var mp = mainProject();
        var subs = mp ? threads.filter(function (t) { return t.project === mp.key && t.kind !== 'orch'; }) : [];
        log.textContent = '';
        if (!subs.length) { log.appendChild(el('li', 'Noch keine Threads. Der Chat startet sie, wenn eine Aufgabe es braucht.', 'chat-tool')); return; }
        GROUPS.forEach(function (g) {
            var rows = subs.filter(g[2]);
            if (!rows.length) return;
            var sec = el('li', null, 'tov-group tov-' + g[0]);
            sec.appendChild(el('div', g[1] + ' · ' + rows.length, 'tov-label'));
            rows.forEach(function (t) {
                var r = el('button', null, 'tov-row'); r.type = 'button';
                var main1 = el('div', null, 'tov-main');
                main1.appendChild(el('span', title(t), 'tov-title'));
                main1.appendChild(el('span', waitsOn(t), 'tov-wait'));
                r.appendChild(main1);
                var meta = el('div', null, 'tov-meta');
                meta.appendChild(el('span', ago(t.updated_at)));
                meta.appendChild(el('span', 'CHF ' + Number(t.spent_chf || 0).toFixed(2)));
                r.appendChild(meta);
                r.addEventListener('click', function () { openThread(t.id); });
                sec.appendChild(r);
            });
            log.appendChild(sec);
        });
    }
    function openOverview() {
        clearTimeout(openTimer);
        cur = { overview: true };
        reset(false);
        $('[data-chat-title]').textContent = 'Threads';
        $('[data-chat-state]').textContent = '';
        show(composer, false);
        history.replaceState(null, '', location.pathname + '?threads=1' + location.hash);
        drawSide(); drawOverview();
    }

    // The threads the orchestrator started, as cards in its chat (newest last).
    function threadCards(orchId) {
        var subs = threads.filter(function (t) { return t.started_by === orchId && t.kind !== 'orch'; }).slice().reverse();
        if (!subs.length) return null;
        var li = el('li', null, 'chat-threads');
        subs.forEach(function (t) {
            var c = el('button', null, 'chat-thread-card'); c.type = 'button';
            c.appendChild(el('span', title(t), 'chat-thread-title'));
            c.appendChild(el('span', STATES[t.state] || (needsYou(t) ? 'wartet auf Sie' : t.state), 'chat-thread-state chat-thread-' + t.state));
            c.addEventListener('click', function () { openThread(t.id); });
            li.appendChild(c);
        });
        return li;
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
            if (r.status === 200) { listTag = r.etag; threads = r.data.threads || []; drawSide(); drawThreadCards(); if (cur && cur.overview) drawOverview(); }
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
    // Follow the bottom only while the person is there (Siran, 13 Dec 2026: the chat kept jumping down while
    // reading); a redraw otherwise keeps where they were.
    var stick = true, lastTop = 0;
    scroller.addEventListener('scroll', function () {
        lastTop = scroller.scrollTop;
        stick = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 80;
    });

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
        show(composer, true); text.placeholder = 'Nachricht an Knovas …';
        setComposer(true, '');
    }
    // The one chat: the open orchestrator of the person's project, or a draft in it (or before it exists).
    function openNew() {
        var mp = mainProject();
        if (mp) {
            var o = orchOf(mp.key);
            if (o && !ENDED[o.state]) return openThread(o.id);
        }
        clearTimeout(openTimer);
        cur = { project: mp ? mp.key : null, kind: 'orch', draft: true, name: MAIN_NAME };
        reset(true); remember(); drawSide();
        text.focus();
        welcome();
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
        stick = true;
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
            // A delivered message is a step that does not raise ``steps``: a message gone from the queue reads the
            // transcript again too, or it vanishes until the answer comes (Siran, 16 Dec 2026).
            var left = window.KnovasChatEcho.queueLeft(mine.queued, t.messages);
            mine.queued = (t.messages || []).map(function (m) { return m.id; });
            if (t.steps !== mine.steps || left) { mine.steps = t.steps; loadTranscript(); } else drawPending(t);
            drawCard(t);
        }).then(scheduleOpen, scheduleOpen);
    }
    function drawHead(t) {
        $('[data-chat-title]').textContent = t.kind === 'orch' ? projectName(t.project) : title(t);
        $('[data-chat-state]').textContent = (t.state === 'queued' && waitingText(t)) ||
            ((STATES[t.state] || '') + (t.end_reason ? ' · ' + reasonText(t.end_reason) : ''));
        var running = t.state === 'running' || t.state === 'queued';
        show($('[data-chat-stop]'), running);
        show($('[data-chat-send]'), true);
        text.placeholder = t.kind === 'orch' ? 'Nachricht an Knovas …' : 'Nachricht an diesen Thread …';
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
    function toBottom(force) { if (force) stick = true; scroller.scrollTop = stick ? scroller.scrollHeight : lastTop; }
    // What the person sent stays visible until the transcript shows it (Siran, 13 and 16 Dec 2026: the question
    // vanished while the chat was thinking: taken from the queue, not yet on the screen's transcript). chat_echo.js.
    var echo = {};
    function drawEcho(t) {
        Array.prototype.forEach.call(log.querySelectorAll('.chat-echo'), function (n) { n.remove(); });
        var mine = cur, sent = mine && mine.id && echo[mine.id];
        if (!sent) return;
        var state = window.KnovasChatEcho.echoState(sent, mine.lastSteps, t || mine.thread);
        if (state === 'done') { delete echo[mine.id]; return; }
        if (state === 'show') { var li = bubble('person', sent); li.classList.add('chat-echo'); log.appendChild(li); }
    }
    function loadTranscript() {
        var mine = cur, n = mine.reads = (mine.reads || 0) + 1;
        call('GET', tUrl(mine.id, '/transcript')).then(function (r) {
            if (cur !== mine || n !== mine.reads || r.status !== 200) return;      // an older read answering late
            mine.lastSteps = r.data.steps || [];
            log.textContent = '';
            if (mine.thread && mine.thread.goal && mine.kind === 'task') log.appendChild(bubble('person', mine.thread.goal, 'Ziel'));
            // a chat's first question is the goal it was started with, never a step of its own
            var first = window.KnovasChatEcho.personGoal(mine.thread);
            if (first) log.appendChild(bubble('person', first));
            // Tool use between two texts folds into one quiet line: «liest im Brain · 12 Abfragen (2 ohne Ergebnis)».
            var fold = null;
            function tools(n, bad) {
                if (!fold) { fold = { calls: 0, bad: 0, li: el('li', '', 'chat-tool') }; log.appendChild(fold.li); }
                fold.calls += n; fold.bad += bad;
                fold.li.textContent = 'liest im Brain · ' + fold.calls + (fold.calls === 1 ? ' Abfrage' : ' Abfragen') +
                    (fold.bad ? ' (' + fold.bad + ' ohne Ergebnis)' : '');
            }
            (r.data.steps || []).forEach(function (s) {
                if (s.kind === 'model_turn' && !s.text && (s.tools || []).length) { tools(s.tools.length, 0); return; }
                if (s.kind === 'tool_result') {
                    tools(0, (s.results || []).filter(function (x) { return x.is_error; }).length); return;
                }
                fold = null;
                if (s.kind === 'user_message') {
                    // in the project chat a thread's relayed question (sender_thread), elsewhere the chat's words
                    log.appendChild(bubble(s.from === 'person' ? 'person' : 'orch', s.text,
                                           s.from === 'person' ? null : (s.sender_thread && mine.kind === 'orch'
                                               ? 'Frage eines Threads' : 'vom Projekt-Chat')));
                } else if (s.kind === 'model_turn') {
                    if (s.text) log.appendChild(bubble('model', s.text));
                    if ((s.tools || []).length) tools(s.tools.length, 0);
                } else if (s.kind === 'tool_result') {
                    var bad = (s.results || []).filter(function (x) { return x.is_error; });
                    if (bad.length) log.appendChild(el('li', bad.map(function (x) { return x.tool; }).join(', ') +
                        ': ohne Ergebnis', 'chat-tool chat-tool-error'));
                }
            });
            // A thread's answer (its result) closes its view, with the documents it names.
            var res = mine.kind === 'task' && mine.thread && mine.thread.result;
            if (res && res.text) {
                log.appendChild(bubble('model', res.text, 'Ergebnis'));
                if ((res.sources || []).length) {
                    var src = el('li', null, 'chat-sources');
                    src.appendChild(el('div', 'Quellen', 'chat-sources-label'));
                    res.sources.forEach(function (x) { src.appendChild(el('div', String(x).split('/').pop(), 'chat-source')); });
                    log.appendChild(src);
                }
            }
            if (mine.thread) threadArtifacts(mine.thread);
            drawPending(mine.thread);
            drawThreadCards();
            if (mine.attached && mine.preamble) log.appendChild(mine.attached);
            toBottom();
        });
    }
    function drawThreadCards() {
        Array.prototype.forEach.call(log.querySelectorAll('.chat-threads:not(.chat-arts)'), function (n) { n.remove(); });
        if (!cur || cur.kind !== 'orch' || !cur.id) return;
        var cards = threadCards(cur.id);
        if (!cards) return;
        var pend = log.querySelector('.chat-pending');
        if (pend) log.insertBefore(cards, pend); else log.appendChild(cards);
    }
    function drawPending(t) {
        Array.prototype.forEach.call(log.querySelectorAll('.chat-pending'), function (n) { n.remove(); });
        drawEcho(t);
        if (!t) return;
        (t.messages || []).forEach(function (m) {
            var li = bubble('person', m.text, m.status === 'discarded' ? 'nicht mehr gelesen' : null);
            li.classList.add('chat-pending');
            log.appendChild(li);
        });
        if (t.state === 'running' || t.state === 'queued') {
            log.appendChild(el('li', t.state === 'running' ? 'denkt …' : (waitingText(t) || 'startet …'),
                               'chat-pending chat-typing'));
            toBottom();
        }
    }

    function setComposer(on, why) {
        text.disabled = !on; $('[data-chat-send]').disabled = !on;
        hint.textContent = why || '';
    }
    var FREE = function (q) { return q && ['choice','form','confirm_write','widget_preview','budget','message'].indexOf(q.kind) < 0; };
    function drawCard(t) {
        var q = cardOf(t);
        if (ENDED[t.state] && t.kind === 'orch') {
            // A new orchestrator in the same project picks up with the next message.
            setComposer(true, ''); cur.draft = true; cur.kind = 'orch'; cur.name = MAIN_NAME;
            cur.card = null; card.textContent = ''; show(card, false); return;
        }
        if (ENDED[t.state]) setComposer(false, 'Dieser Thread ist beendet.');
        else if (FREE(q)) { setComposer(true, ''); text.placeholder = 'Ihre Antwort …'; }   // a free question: answer below, like Claude
        else if (q && q.kind !== 'message') setComposer(false, 'Bitte zuerst die Frage oben beantworten.');
        else setComposer(true, '');
        cur.card = q;
        if (!q || q.kind === 'message') { card.textContent = ''; show(card, false); card.removeAttribute('data-q'); return; }
        if (card.getAttribute('data-q') === q.question_id) return;      // the person may be typing in a form
        card.textContent = ''; card.setAttribute('data-q', q.question_id); show(card, true);
        if (FREE(q)) { var qp = document.createElement('p'); qp.className = 'ki-card-question'; qp.textContent = q.question || ''; card.appendChild(qp); return; }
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
                else say('[data-chat-error]', (r.data.write && r.data.write.text) || (r.data.page && r.data.page.text) || '');   // E15/E16: what was written or saved
                card.removeAttribute('data-q'); mine.tag = null; refreshOpen(); listTag = null; pollList();
            });
        }, { threadId: mine.id });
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
                    if (r.status === 201) { echo[r.data.id] = value; listTag = null; pollList(); openThread(r.data.id); return true; }
                    // busy or briefly down (429, 5xx): try again by itself, up to 3 times
                    if ((r.status === 429 || r.status >= 500) && (mine.tries = (mine.tries || 0) + 1) <= 3) {
                        say('[data-chat-error]', 'Einen Moment, der Chat startet gleich …');
                        return new Promise(function (ok) { setTimeout(ok, 6000); }).then(function () { return send(value, retried); });
                    }
                    if (r.data.reason === 'orchestrator_exists') { listTag = null; pollList().then(function () { openProject(mine.project); }); }
                    say('[data-chat-error]', r.data.text || 'Der Chat wurde nicht gestartet.');
                    return false;
                });
            });
        }
        var q = mine.card;
        var seen = q && q.kind === 'message' ? q.question_id : null;
        var full = (mine.preamble ? mine.preamble + '\n\n' : '') + value;
        return call('POST', cUrl(mine.id, '/messages'), { text: full, seen_question_id: seen }).then(function (r) {
            if (r.status === 202 || r.status === 200) { echo[mine.id] = value; mine.preamble = ''; say('[data-chat-error]', ''); mine.tag = null; refreshOpen(); listTag = null; return true; }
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
        stick = true;
        ev.preventDefault();
        var value = text.value.trim();
        if (!value) return;
        if (!cur) openNew();
        setComposer(false, 'wird gesendet …');
        var fq = cur && !cur.draft && FREE(cur.card) ? cur.card : null;
        var done = fq ? call('POST', tUrl(cur.id, '/answer'), { question_id: fq.question_id, answer: value }).then(function (r) {
            var ok = r.status === 200 || r.status === 202;
            if (!ok) say('[data-chat-error]', r.data.text || 'Die Antwort wurde nicht angenommen.');
            card.removeAttribute('data-q'); cur.tag = null; refreshOpen(); listTag = null; pollList();
            return ok;
        }) : send(value);
        done.then(function (ok) {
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
    // A demo's opening line (CHAT_WELCOME_PROMPT): sent once by itself when a fresh conversation opens, so the day
    // starts with the chat's welcome (meetings, overnight mail).
    var WELCOME = root.getAttribute('data-chat-welcome') || '', wantWelcome = false;
    function welcome() {
        if (!WELCOME || !wantWelcome || !cur || !cur.draft || text.value) return;
        wantWelcome = false;
        text.value = WELCOME;
        composer.requestSubmit();
    }
    // «Neu beginnen»: a fresh conversation (a new orchestrator in the same chat); the old one and its threads stay
    // in the overview. For a clean start, e.g. before a demo.
    $('[data-chat-restart]').addEventListener('click', function () {
        wantWelcome = true;
        if (!cur || cur.kind !== 'orch' || cur.draft) { openNew(); return; }
        if (!window.confirm('Neues Gespräch beginnen? Das bisherige und seine Threads bleiben unter «Threads».'))  { wantWelcome = false; return; }
        var old = cur;
        call('POST', tUrl(old.id, '/stop'), {}).then(function () {
            clearTimeout(openTimer);
            cur = { project: old.project, kind: 'orch', draft: true, name: MAIN_NAME };
            reset(true); history.replaceState(null, '', location.pathname); listTag = null; pollList(); drawSide(); text.focus();
            welcome();
        });
    });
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
            if (r.data.unnamed) parts.push(r.data.unnamed + ' Knoten, deren Namen das Brain gerade nicht rechtzeitig geliefert hat');
            note.textContent = parts.join(' · ');
        });
    });

    // The shell (shell.js) opens a chat by its name: «Brain Builder» is the Begleiter's chat. An existing project of
    // that name opens; otherwise a draft that gets the name when the first message is sent.
    // The shell (shell.js) brings things into the one chat: the Begleiter's step (Brain Builder) or an e-mail from the
    // Posteingang. The preamble goes with the next message; the prefill stands in the box for the person to send.
    function bringIn(preamble, prefill, shown, hint) {
        openNew();
        cur.preamble = preamble || '';
        if (shown) {
            var att = document.createElement('details'); att.className = 'chat-attached'; att.open = true;
            var sum = document.createElement('summary'); sum.textContent = shown.title; att.appendChild(sum);
            var pre = document.createElement('div'); pre.className = 'chat-attached-body'; pre.textContent = shown.body; att.appendChild(pre);
            main.classList.remove('chat-is-new'); show($('[data-chat-empty]'), false);
            log.appendChild(att); show(log, true); toBottom();
            cur.attached = att;
        }
        if (hint) text.placeholder = hint;
        text.value = prefill || ''; grow(); text.focus();
    }
    window.KnovasChat = {
        openNamed: function (name, hint) {
            bringIn(name === 'Brain Builder' ? 'Brain Builder: Datenflüsse, Datenzugriff, Personen und Agenten dieses Mandanten. Ändere nichts ohne meine Bestätigung.' : '', '', null, hint);
        },
        compose: function (name, preamble, prefill, shown) { bringIn(preamble, prefill, shown); },
        openNew: openNew
    };
    $('[data-chat-new]').addEventListener('click', function () { text.placeholder = 'Nachricht an Knovas …'; });

    document.addEventListener('visibilitychange', function () { if (!document.hidden) { pollList(); if (cur && !cur.draft) refreshOpen(); } });
    loadModels();
    var q = new URLSearchParams(location.search);       // read before openNew() rewrites the address
    openNew();
    loadProjects().then(pollList).then(function () {
        pollArtifacts();
        if (q.get('artefakt')) openArtifact(q.get('artefakt'));
        else if (q.get('thread')) openThread(q.get('thread'));
        else if (q.get('threads')) openOverview();
        else if (!cur || !cur.preamble) openNew();
    });
})();
