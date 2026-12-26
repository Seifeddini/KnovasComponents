/* «KI-Chat» (SS-1242 E11; web_interface/chat_routes.py). 12 Dec 2026 (Siran: "one orchestrator chat that can spawn
 * independent threads, just like claude"): each person has ONE chat, the orchestrator of their own project MAIN_NAME.
 * The threads it starts are listed on the left and below the chat: a card for each that is open, one line for all others; each opens on its own. A finished
 * orchestrator is followed by a new one in the same project with the next message. Older chats are not listed.
 *
 * 20 Dec 2026 (Siran: "a mini Peter in every employee's hands"; BET-2026-12-ai-center): the page opens on «Heute»: what
 * waits for the person, the morning brief (the newest thread whose title starts with «Morgenbrief», written by the
 * morning start from the Brain's process) and the one box, which sends to the chat. On the left «Arbeit» lists what
 * Knovas does for the person (every thread that is not a conversation), «Abläufe» the company's processes as the Brain
 * holds them (GET /chat/api/processes, read as the person); a process opens as a sheet: its steps and who does each
 * (GET /chat/api/processes/<node id>).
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
    // Why a thread ended (agents ``end_reason``), in the person's words; «done» and «stopped» say nothing the state does not.
    var REASONS = { budget_exhausted: 'das Budget ist aufgebraucht', cost_ceiling: 'die Kostengrenze ist erreicht',
                    step_limit: 'zu viele Schritte', provider_error: 'das KI-Modell hat nicht geantwortet',
                    model_refused: 'das KI-Modell hat abgelehnt', tool_refused: 'ein Werkzeug hat abgelehnt',
                    no_endpoint: 'es ist kein KI-Modell eingerichtet', internal_error: 'ein Fehler im KI-Dienst',
                    no_grant: 'die Berechtigung fehlt', model_not_offered: 'das KI-Modell steht nicht zur Verfügung',
                    model_mismatch: 'das KI-Modell steht nicht zur Verfügung',
                    model_not_allowed: 'das KI-Modell ist für diese Daten nicht zugelassen',
                    policy_unavailable: 'die Regeln für die KI-Modelle sind gerade nicht lesbar', done: '', stopped: '',
                    too_many_restarts: 'die Arbeit wurde zu oft unterbrochen',
                    tenant_disabled: 'der KI-Dienst ist für die Firma ausgeschaltet',
                    // SS-1769: why a process of the Brain cannot be run (agents broker/processes.py why_not), «er» = the process
                    key_not_usable: 'sein Schlüssel oder der eines Schritts ist nicht verwendbar',
                    not_marked_runnable: 'er ist nicht als ausführbar markiert',
                    step_not_listed: 'seine Schritte stimmen nicht mit seiner Liste der Schritte überein',
                    too_many_steps: 'er hat mehr als 20 Schritte',
                    way_leaves_the_process: 'ein Weg führt aus ihm hinaus',
                    way_on_goes_back: 'ein Weg nach vorn führt zu einem früheren Schritt',
                    no_single_first_step: 'sein erster Schritt ist nicht eindeutig',
                    no_final_step: 'er hat keinen letzten Schritt',
                    step_without_role: 'einem Schritt fehlt die Rolle',
                    agent_alone_outside: 'ein Schritt, den Knovas allein ausführt, wirkt nach aussen' };
    function reasonText(code) {
        if (!code) return '';
        return REASONS.hasOwnProperty(code) ? REASONS[code] : (WAITS[code] || code);
    }
    function ended(t) { var why = reasonText(t.end_reason); return why ? ' (' + why + ')' : ''; }

    var MAIN_NAME = 'Knovas-Chat';
    var projects = [], threads = [], listTag = null, models = [];
    var listKnown = false, projectsKnown = false, projectsBusy = null;     // read once: before that nothing is claimed
    function mainProject() {
        return projects.filter(function (p) { return p.name === MAIN_NAME && p.status !== 'archived'; })[0] || null;
    }
    // cur: what is open. A chat {id, project, kind, draft: bool, tag, steps, card, thread}, or one of the pages
    // {today}, {overview} («Arbeit»), {processes} («Abläufe»), {process: key} (one process), {artifact: id}.
    var cur = null, listTimer = null, openTimer = null;
    var processesApi = root.getAttribute('data-processes-api'), morningApi = root.getAttribute('data-morning-api');
    var demoResetApi = root.getAttribute('data-demo-reset-api');
    var meName = root.getAttribute('data-me-name') || '';
    var SIDE_MAX = 6;                       // rows per list on the left; the rest is behind «alle ansehen»
    var DUE_MAX = 3;                        // cards under «Wartet auf Sie» on «Heute»; the rest stands on «Arbeit»
    var ASK = 'Fragen Sie Knovas, oder sagen Sie, was zu tun ist …';     // the one box, on every page

    function show(node, on) { if (node) node.hidden = !on; }
    // ``calm``: a note that something takes a moment, not a fault (the line above the box is red otherwise)
    function say(sel, value, calm) { var n = $(sel); if (n) { n.textContent = value || ''; n.classList.toggle('is-wait', !!calm); show(n, !!value); } }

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
    // Once the chat that started a job has ended, nobody there answers: then the question is the person's.
    function asksChat(t) {
        var q = cardOf(t), by = t.started_by ? threads.filter(function (x) { return x.id === t.started_by; })[0] : null;
        return !!t.started_by && t.kind !== 'orch' && !(q && PERSON_ONLY[q.kind]) && !(by && ENDED[by.state]);
    }
    function needsYou(t) { var q = cardOf(t); return !!q && !ENDED[t.state] && !asksChat(t); }
    // The chat itself asks the person something with a card of its own. Its idle wait for the next message is none.
    function chatAsks() {
        var mp = mainProject(), o = mp ? orchOf(mp.key) : null, q = cardOf(o);
        return o && q && q.kind !== 'message' && !ENDED[o.state] ? o : null;
    }
    // A new answer in the chat that the person has not read on this device yet: one dot on «Chat».
    function seenSteps(o, now) {
        try {
            var all = JSON.parse(localStorage.getItem('knovas.chat.seen') || '{}');
            if (!now && all.hasOwnProperty(o.id)) return all[o.id];
            var keep = {}; keep[o.id] = o.steps;
            localStorage.setItem('knovas.chat.seen', JSON.stringify(keep));
        } catch (e) { /* no storage: no dot */ }
        return o.steps;
    }
    function chatNew() {
        var mp = mainProject(), o = mp ? orchOf(mp.key) : null;
        if (!o) return false;
        if (onChat() && !document.hidden) { seenSteps(o, true); return false; }
        return o.state !== 'running' && o.state !== 'queued' && o.steps > seenSteps(o);
    }
    // Everything that waits for the person: the chat's own question first, then the jobs' questions.
    function dueNow() { var o = chatAsks(); return (o ? [o] : []).concat(work().filter(needsYou)); }
    function title(t) {
        if (t.title) return t.title;
        if (t.goal) return String(t.goal).split('\n')[0].slice(0, 80);      // until the service has cut a title
        var d = t.created_at ? new Date(t.created_at) : null;
        return 'Arbeit' + (d && !isNaN(d) ? ' vom ' + d.toLocaleDateString('de-CH') : '');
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
    // «Arbeit»: what Knovas does for the person, every thread that is not a conversation itself. The morning briefs
    // belong to «Heute»; one shows here only while it asks the person something.
    function when(iso) { var d = iso ? new Date(iso) : null; return d && !isNaN(d) ? d.getTime() : 0; }
    function isBrief(t) { return t.kind !== 'orch' && /^Morgenbrief(\s|$)/.test(title(t)); }
    function work() {
        return threads.filter(function (t) { return t.kind !== 'orch' && (!isBrief(t) || needsYou(t)); })
            .sort(function (a, b) { return when(b.updated_at || b.created_at) - when(a.updated_at || a.created_at); });
    }
    function runs(t) { return !ENDED[t.state] && !needsYou(t); }
    // Where a job stands in its own checklist: {at, of, text}; null without a checklist.
    function stepOf(t) {
        var list = t.checklist || [];
        if (!list.length) return null;
        var done = list.filter(function (c) { return c.state === 'done'; }).length;
        var now = list.filter(function (c) { return c.state === 'current'; })[0];
        if (!done && !now) return null;                    // a plan nobody ticked yet says nothing about where the job is
        return { at: Math.min(done + 1, list.length), of: list.length, text: now ? now.text : '' };
    }
    function onChat() {
        return !!cur && !cur.today && !cur.overview && !cur.processes && !cur.process && !cur.artifact && !cur.loading &&
            (!!cur.draft || cur.kind === 'orch');
    }
    // While the inbox covers the pages, none of them is the open one.
    function away() { return /^#posteingang/.test(location.hash); }
    function mark(node, on) { if (on && !away()) node.setAttribute('aria-current', 'true'); else node.removeAttribute('aria-current'); }
    function svg(paths, cls) {
        var ns = 'http://www.w3.org/2000/svg', s = document.createElementNS(ns, 'svg');
        s.setAttribute('viewBox', '0 0 24 24'); s.setAttribute('aria-hidden', 'true'); s.setAttribute('focusable', 'false');
        s.setAttribute('class', cls || 'mp-icon');
        paths.forEach(function (d) { var path = document.createElementNS(ns, 'path'); path.setAttribute('d', d); s.appendChild(path); });
        return s;
    }

    // How a job stands, in one short line and one colour: the same words on the left, in the chat and in the lists.
    function stand(t) {
        if (needsYou(t)) return ['Wartet auf Sie', 'is-due'];
        // a job the chat started asks the chat; the chat answers it or asks the person (amber once it does)
        if (cardOf(t) && !ENDED[t.state] && asksChat(t)) return ['Rückfrage im Chat', chatAsks() ? 'is-due' : 'is-run'];
        if (t.state === 'done') return ['Fertig', 'is-done'];
        if (t.state === 'failed') return ['Abgebrochen', 'is-bad'];
        if (t.state === 'stopped') return ['Angehalten', 'is-off'];
        var at = stepOf(t);
        return ['Knovas arbeitet' + (at ? ' · Schritt ' + at.at + ' von ' + at.of : ''), 'is-run'];
    }
    // -- the left column: «Arbeit», «Abläufe», the artifacts --------------------------------------------------
    function sideHead(name, hint, open, current, due) {
        var h = el(open ? 'button' : 'div', null, 'mp-head');
        if (open) { h.type = 'button'; h.addEventListener('click', open); }
        h.appendChild(el('span', name, 'mp-head-name'));
        if (hint) h.appendChild(el('span', hint, 'mp-head-hint' + (due ? ' is-due' : '')));
        mark(h, !!current);
        return h;
    }
    function sideItem(name, open, current) {
        var b = el('button', null, 'chat-item'); b.type = 'button';
        var n = el('span', name, 'chat-item-title'); n.setAttribute('dir', 'auto'); n.title = name;
        b.appendChild(n);
        mark(b, !!current);
        b.addEventListener('click', open);
        return b;
    }
    function drawSide() {
        var nav = $('[data-chat-projects]');
        nav.textContent = '';
        var onMain = onChat();
        mark($('[data-chat-new]'), onMain);
        mark($('[data-chat-today]'), !!(cur && cur.today));
        $('[data-chat-restart]').hidden = !(onMain && !cur.draft);
        var jobs = work(), due = jobs.filter(needsYou), running = jobs.filter(runs);
        var count = $('[data-today-count]'), waits = dueNow().length;
        count.textContent = waits ? String(waits) : '';
        count.hidden = !waits;
        count.title = waits === 1 ? 'Eine Frage wartet auf Sie' : waits + ' Fragen warten auf Sie';
        var dot = $('[data-chat-dot]'), asks = !!chatAsks(), fresh = !asks && chatNew();
        if (dot) {
            show(dot, (asks || fresh) && !onMain);
            dot.className = 'mp-dot' + (asks ? ' is-due' : '');
            dot.title = asks ? 'Knovas hat eine Frage an Sie' : 'Neue Antwort im Chat';
        }
        // What waits for the person first, then what runs; what is finished stands behind «alle ansehen».
        nav.appendChild(sideHead('Arbeit', jobs.length ? 'alle ansehen' : '', jobs.length ? openOverview : null,
                                 cur && cur.overview));
        var open = due.concat(running);
        if (!open.length) nav.appendChild(el('p', !listKnown ? 'wird gelesen …' : jobs.length ? 'Nichts offen.' : 'Noch nichts. Sagen Sie Knovas, was zu tun ist.', 'mp-none'));
        open.slice(0, SIDE_MAX).forEach(function (t) {
            var b = el('button', null, 'mp-job'); b.type = 'button';
            var n = el('span', title(t), 'mp-job-title'); n.setAttribute('dir', 'auto'); n.title = title(t);
            b.appendChild(n);
            var how = stand(t);
            b.appendChild(el('span', how[0], 'mp-job-state ' + how[1]));
            mark(b, !!(cur && cur.id === t.id));
            b.addEventListener('click', function () { openThread(t.id); });
            nav.appendChild(b);
        });
        if (open.length > SIDE_MAX) {
            var more = el('button', (open.length - SIDE_MAX) + ' weitere', 'mp-more'); more.type = 'button';
            more.addEventListener('click', openOverview);
            nav.appendChild(more);
        }
        drawSideProcesses(nav);
        drawSideArtifacts(nav);
    }
    // -- artifacts (E17, cherry-picked 12 Dec): Markdown files the threads saved; preview, edit as a new version, download
    var artifactsApi = root.getAttribute('data-artifacts-api'), artifacts = [], artTag = null, artTimer = null;
    // A short cell of a table (a date, a time, a name) stays on one line; the long ones take the room that is left.
    function tidyTables(node) {
        Array.prototype.forEach.call(node.querySelectorAll('th, td'), function (c) { if (c.textContent.length <= 18) c.classList.add('md-keep'); });
    }
    function mdInto(node, value) { node.innerHTML = window.KnovasMarkdown.render(value || ''); node.classList.add('chat-md'); tidyTables(node); }
    // A morning brief's own artifact: the brief stands on «Heute», and one a day would push the person's work out of
    // the newest few. Known by its thread; before the threads are read, by its title «Morgenbrief TT.MM.JJJJ».
    function briefArt(a) {
        var t = threads.filter(function (x) { return x.id === a.thread_id; })[0];
        return t ? isBrief(t) : /^Morgenbrief \d{2}\.\d{2}\.\d{4}/.test(a.title || '');
    }
    function myArtifacts() {
        // all of the person's artifacts (the service lists only theirs); the chat project's key changes with
        // «Neu beginnen» and between Platform versions, so filtering by it hid real artifacts (Siran, 13 Dec 2026).
        // The briefs' own are left out, except one that is open (its page behind «Verlauf» shows it as a card).
        return artifacts.filter(function (a) { return !briefArt(a) || !!(cur && cur.artifact === a.id); });
    }
    // The newest few stand on the left (the service lists them newest first), the one that is open among them; the
    // rest opens in place behind «N weitere», so a month of work does not make the column a long list.
    var ARTS_MAX = 5, artsAll = false;
    function drawSideArtifacts(nav) {
        var mine = myArtifacts();
        if (!mine.length) return;                      // no empty section: the column stays short
        nav.appendChild(sideHead('Artefakte', '', null, false));
        var shown = artsAll ? mine : mine.slice(0, ARTS_MAX);
        if (!artsAll && cur && cur.artifact && !shown.some(function (a) { return a.id === cur.artifact; })) {
            var open = mine.filter(function (a) { return a.id === cur.artifact; })[0];
            if (open) shown = shown.slice(0, ARTS_MAX - 1).concat([open]);
        }
        shown.forEach(function (a) {
            var b = el('button', null, 'chat-item chat-art-item'); b.type = 'button';
            b.appendChild(el('span', a.title, 'chat-item-title'));
            b.appendChild(el('span', 'v' + a.version, 'chat-item-end'));
            if (cur && cur.artifact === a.id) b.setAttribute('aria-current', 'true');
            b.addEventListener('click', function () { openArtifact(a.id); });
            nav.appendChild(b);
        });
        if (mine.length > ARTS_MAX) {
            var more = el('button', artsAll ? 'weniger zeigen' : (mine.length - shown.length) + ' weitere', 'mp-more'); more.type = 'button';
            more.setAttribute('aria-expanded', artsAll ? 'true' : 'false');
            more.addEventListener('click', function () { artsAll = !artsAll; drawSide(); });
            nav.appendChild(more);
        }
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
            var b = el('button', null, 'chat-thread-card chat-art-card'); b.type = 'button';
            b.appendChild(svg(['M7 3h7l4 4v14H7z', 'M14 3v4h4', 'M10 12h5M10 16h5'], 'chat-art-icon'));
            var body = el('span', null, 'chat-art-body');
            body.appendChild(el('span', a.title, 'chat-thread-title'));
            body.appendChild(el('span', 'Artefakt · Version ' + a.version, 'chat-thread-state'));
            b.appendChild(body);
            b.appendChild(el('span', 'Öffnen', 'chat-art-open'));
            b.addEventListener('click', function () { openArtifact(a.id); });
            li.appendChild(b);
        });
        log.appendChild(li);
    }
    function openArtifact(id) {
        if (cur && cur.artifactDirty && !window.confirm('Ungespeicherte Änderungen verwerfen?')) return;
        call('GET', artifactsApi + '/' + encodeURIComponent(id)).then(function (r) {
            if (r.status !== 200) {
                if (cur && cur.loading) openToday();           // named by the address and not there: the day, not an empty page
                say('[data-chat-error]', r.data.text || 'Das Artefakt ist nicht lesbar.'); return;
            }
            var a = r.data;
            clearTimeout(openTimer);
            cur = { artifact: a.id, version: a.version };
            openPage('artifact'); show(composer, false);
            var from = threads.filter(function (t) { return t.id === a.thread_id; })[0];
            history.replaceState(null, '', location.pathname + '?artefakt=' + encodeURIComponent(a.id));
            var wrap = el('li', null, 'art-view');
            var bar = el('div', null, 'art-bar');
            // The title is the page's head, and it can be changed there.
            // a long title stands on two lines (a text area of one line that grows; Enter does not break it)
            var tIn = el('textarea', null, 'art-title'); tIn.rows = 1; tIn.value = a.title; tIn.maxLength = 200; tIn.setAttribute('aria-label', 'Titel');
            function fitTitle() { tIn.style.height = 'auto'; tIn.style.height = tIn.scrollHeight + 'px'; }
            tIn.addEventListener('input', function () { tIn.value = tIn.value.replace(/[\r\n]+/g, ' '); fitTitle(); });
            tIn.addEventListener('keydown', function (ev) { if (ev.key === 'Enter') ev.preventDefault(); });
            var meta = el('p', 'Version ' + a.version + (from && title(from) !== a.title ? ' · aus «' + title(from) + '»' : ''), 'art-meta');
            wrap.appendChild(tIn); wrap.appendChild(meta);
            var bPrev = el('button', 'Vorschau', 'art-tab'), bEdit = el('button', 'Bearbeiten', 'art-tab');
            var bSave = el('button', 'Speichern', 'art-save'), dl = el('a', 'Herunterladen', 'art-link');
            [bPrev, bEdit, bSave].forEach(function (b) { b.type = 'button'; });
            dl.href = artifactsApi + '/' + encodeURIComponent(a.id) + '/download'; dl.setAttribute('download', '');
            bSave.disabled = true;
            var bDel = el('button', 'Löschen', 'art-link art-delete'); bDel.type = 'button';
            bar.appendChild(bPrev); bar.appendChild(bEdit); bar.appendChild(bSave); bar.appendChild(dl); bar.appendChild(bDel);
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
            if (from) { var back = el('button', 'Zur Arbeit', 'art-link'); back.type = 'button';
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
                    meta.textContent = 'Version ' + mine.version + ' · gespeichert';
                    pollArtifacts();
                });
            });
            mode(false);
            fitTitle();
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
        if (t.state === 'running') {
            var at = stepOf(t);
            return at && at.text ? 'Schritt ' + at.at + ' von ' + at.of + ': ' + at.text : 'Knovas arbeitet …';
        }
        if (t.state === 'queued') return waitingText(t) || 'startet …';
        if (t.state === 'failed') return 'abgebrochen' + ended(t);
        if (t.state === 'done') return t.verdict === 'rejected' ? 'fertig, vom Chat abgelehnt' : 'fertig';
        return STATES[t.state] || t.state;
    }
    function page(titleText, sub) {
        var head = el('li', null, 'pg-head');
        head.appendChild(el('h1', titleText, 'pg-title'));
        if (sub) head.appendChild(el('p', sub, 'pg-sub'));
        return head;
    }
    // What waits for the person is a card: what it is, since when, the question itself, and «Öffnen».
    var ASKS = { confirm_write: 'Änderung im Brain', budget: 'Budget', form: 'Angaben', page_review: 'Seite', widget_preview: 'Vorschau' };
    function dueCard(t) {
        var q = cardOf(t) || {}, r = el('button', null, 'tov-row tov-card'); r.type = 'button';
        var main1 = el('div', null, 'tov-main');
        var chat = t.kind === 'orch', asked = q.question ? String(q.question).slice(0, 240) : '';
        main1.appendChild(el('span', (chat ? (ASKS[q.kind] ? ASKS[q.kind] + ' im Chat' : 'Frage im Chat') : (ASKS[q.kind] || 'Frage')) +
            (ago(t.updated_at) ? ' · ' + ago(t.updated_at) : ''), 'tov-kicker'));
        main1.appendChild(el('span', chat ? (asked || 'Knovas braucht Ihre Antwort.') : title(t), 'tov-title'));
        if (!chat) main1.appendChild(el('span', asked || (q.kind === 'message' ? 'Knovas wartet auf Ihre Nachricht.'
            : 'Knovas braucht Ihre Antwort.'), 'tov-wait'));
        r.appendChild(main1);
        r.appendChild(el('span', 'Öffnen', 'tov-open'));
        r.addEventListener('click', function () { openThread(t.id); });
        return r;
    }
    function jobRow(t) {
        if (needsYou(t) || (t.kind === 'orch' && chatAsks() === t)) return dueCard(t);
        var r = el('button', null, 'tov-row tov-is-' + t.state); r.type = 'button';
        var main1 = el('div', null, 'tov-main');
        main1.appendChild(el('span', title(t), 'tov-title'));
        main1.appendChild(el('span', waitsOn(t), 'tov-wait'));
        r.appendChild(main1);
        var meta = el('div', null, 'tov-meta');
        meta.appendChild(el('span', ago(t.updated_at)));
        if (isAdmin) meta.appendChild(el('span', 'CHF ' + Number(t.spent_chf || 0).toFixed(2)));   // cost: administrators only
        r.appendChild(meta);
        r.addEventListener('click', function () { openThread(t.id); });
        return r;
    }
    // One group of rows under its label; the rows stand in one list. Where only the first rows are shown, the label
    // counts all of them (count) and «alle ansehen» opens the whole list (all).
    function group(label, rows, cls, count, all) {
        var sec = el('li', null, 'tov-group' + (cls ? ' ' + cls : ''));
        var lab = el(all ? 'span' : 'div', label + ' · ' + (count || rows.length), 'tov-label');
        if (all) {
            var head = el('div', null, 'td-sec-head'), acts = el('span', null, 'td-acts');
            head.appendChild(lab);
            acts.appendChild(quiet('alle ansehen', all));
            head.appendChild(acts);
            sec.appendChild(head);
        } else sec.appendChild(lab);
        var list = el('div', null, 'tov-list');
        rows.forEach(function (r) { list.appendChild(r); });
        sec.appendChild(list);
        return sec;
    }
    function drawOverview() {
        var subs = work();
        log.textContent = '';
        log.appendChild(page('Arbeit', 'Was Knovas für Sie erledigt: auf Ihren Auftrag, oder von selbst nach einem Ablauf.'));
        if (!subs.length) { log.appendChild(el('li', 'Noch nichts. Sagen Sie Knovas, was zu tun ist.', 'pg-none')); return; }
        GROUPS.forEach(function (g) {
            var rows = subs.filter(g[2]);
            if (!rows.length) return;
            log.appendChild(group(g[1], rows.map(jobRow), 'tov-' + g[0]));
        });
    }
    function openPage(view) {
        clearTimeout(openTimer);
        reset(false);
        main.setAttribute('data-view', view);
        show($('[data-chat-head]'), false);
        stick = false; lastTop = 0; scroller.scrollTop = 0;
    }
    function openOverview() {
        cur = { overview: true };
        openPage('work');
        text.placeholder = ASK;
        history.replaceState(null, '', location.pathname + '?arbeit=1' + location.hash);
        drawSide(); drawOverview();
    }

    // -- «Abläufe»: the company's processes, as the person reads them from the Brain ------------------------------
    // Two reads, because the Brain counts a read per node: the list without steps (GET processes), and one process
    // with its own steps when its sheet opens (GET processes/<node id>). A sheet read before is shown at once and
    // read again behind it, so a change in the Brain shows without a reload.
    var processes = null, processesNote = '', processesBusy = null;        // null: not read yet
    var sheets = {};                                                        // node id -> {data, busy, note, gone}
    function processRef(p) { return p.key || p.id; }
    function processOf(ref) { return (processes || []).filter(function (p) { return processRef(p) === ref; })[0] || null; }
    function loadSheet(x) {
        var s = sheets[x.id] || (sheets[x.id] = { data: null, busy: false, note: '', gone: false });
        if (s.busy || !processesApi) return;
        s.busy = true;
        call('GET', processesApi + '/' + encodeURIComponent(x.id)).then(function (r) {
            var before = JSON.stringify([s.data, s.note, s.gone]);
            s.busy = false; s.note = ''; s.gone = false;
            if (r.status === 200) s.data = r.data;
            else if (r.status === 404) { s.data = null; s.gone = true; }
            else s.note = r.data.text || 'Die Schritte sind gerade nicht lesbar.';
            if (cur && cur.process === processRef(x) && before !== JSON.stringify([s.data, s.note, s.gone])) drawProcess();
        });
    }
    function loadProcesses() {
        if (!processesApi) { processes = []; return Promise.resolve(); }
        if (processesBusy) return processesBusy;
        processesBusy = call('GET', processesApi).then(function (r) {
            processesBusy = null;
            if (r.status === 200) { processes = r.data.processes || []; processesNote = ''; }
            else { processesNote = r.data.text || 'Die Abläufe sind gerade nicht lesbar.'; }
            drawSide();
            nameSources();
            if (cur && cur.processes) drawProcesses();
            if (cur && cur.process) {
                var open = processOf(cur.process);
                if (open && !(sheets[open.id] || {}).data) loadSheet(open);
                drawProcess();
            }
        });
        return processesBusy;
    }
    function drawSideProcesses(nav) {
        var all = processes || [];
        nav.appendChild(sideHead('Abläufe', all.length ? 'alle ansehen' : '', all.length ? openProcesses : null,
                                 cur && cur.processes));
        if (!all.length) {
            nav.appendChild(el('p', processesNote || (processes === null ? 'werden im Brain gelesen …'
                : 'Im Brain ist noch kein Ablauf beschrieben.'), 'mp-none'));
            return;
        }
        // On the left what Knovas carries out; the company's other processes stand behind «alle ansehen».
        var mine = all.filter(function (x) { return x.runnable; });
        (mine.length ? mine : all).slice(0, SIDE_MAX + 2).forEach(function (x) {
            var b = sideItem(x.name, function () { openProcess(processRef(x)); }, cur && cur.process === processRef(x));
            if (x.step_count) b.appendChild(el('span', x.step_count + (x.step_count === 1 ? ' Schritt' : ' Schritte'), 'chat-item-end'));
            nav.appendChild(b);
        });
    }
    var REACH = { external: 'geht nach aussen', irreversible: 'lässt sich nicht zurücknehmen' };
    function stepsLine(x) {
        var n = x.step_count || 0;
        return !n ? 'keine Schritte beschrieben' : n + (n === 1 ? ' Schritt' : ' Schritte');
    }
    function drawProcesses() {
        log.textContent = '';
        log.appendChild(page('Abläufe', 'So arbeitet Ihre Firma. Knovas liest diese Abläufe im Brain und hält sich an ihre Schritte.'));
        var all = processes || [];
        if (!all.length) {
            log.appendChild(el('li', processesNote || (processes === null ? 'Die Abläufe werden im Brain gelesen …'
                : 'Im Brain ist noch kein Ablauf beschrieben.'), 'pg-none'));
            return;
        }
        [['Das erledigt Knovas mit Ihnen', function (x) { return x.runnable; }],
         ['Weitere Abläufe und Weisungen', function (x) { return !x.runnable; }]].forEach(function (g) {
            var rows = all.filter(g[1]);
            if (!rows.length) return;
            log.appendChild(group(g[0], rows.map(function (x) {
                var r = el('button', null, 'tov-row'); r.type = 'button';
                var main1 = el('div', null, 'tov-main');
                main1.appendChild(el('span', x.name, 'tov-title'));
                main1.appendChild(el('span', x.starts || x.description || '', 'tov-wait'));
                r.appendChild(main1);
                var meta = el('div', null, 'tov-meta');
                if (x.owner) meta.appendChild(el('span', x.owner));
                meta.appendChild(el('span', stepsLine(x)));
                r.appendChild(meta);
                r.addEventListener('click', function () { openProcess(processRef(x)); });
                return r;
            })));
        });
    }
    function openProcesses() {
        cur = { processes: true };
        openPage('processes');
        text.placeholder = ASK;
        history.replaceState(null, '', location.pathname + '?ablaeufe=1' + location.hash);
        drawSide(); drawProcesses();
        loadProcesses();                                   // the Brain may have changed since the page was loaded
    }
    function drawProcess() {
        var listed = processOf(cur.process), sheet = listed ? sheets[listed.id] : null;
        var x = (sheet && sheet.data) || listed;
        log.textContent = '';
        var back = el('li', null, 'pv-back');
        var all = el('button', 'Abläufe', 'pv-back-link'); all.type = 'button';
        all.addEventListener('click', openProcesses);
        back.appendChild(all); back.appendChild(el('span', 'aus dem Brain', 'pv-origin'));
        log.appendChild(back);
        if (!x || (sheet && sheet.gone)) {
            log.appendChild(el('li', processesNote || (processes === null ? 'Der Ablauf wird im Brain gelesen …'
                : 'Diesen Ablauf gibt es im Brain nicht, oder Sie dürfen ihn nicht sehen.'), 'pg-none'));
            text.placeholder = ASK;
            return;
        }
        var head = el('li', null, 'pg-head');
        head.appendChild(el('h1', x.name, 'pg-title'));
        if (x.description) head.appendChild(el('p', x.description, 'pg-sub'));
        log.appendChild(head);
        var facts = el('li', null, 'pv-facts');
        [['Startet', x.starts], ['Verantwortlich', x.owner], ['Grundlage', x.basis]].forEach(function (f) {
            if (!f[1]) return;
            var row = el('div', null, 'pv-fact');
            row.appendChild(el('span', f[0], 'pv-fact-name')); row.appendChild(el('span', f[1], 'pv-fact-value'));
            facts.appendChild(row);
        });
        if (facts.children.length) log.appendChild(facts);
        var steps = sheet && sheet.data ? sheet.data.steps || [] : null;          // null: not read yet
        var n = steps ? steps.length : x.step_count || 0;
        var li = el('li', null, 'pv-steps-wrap');
        li.appendChild(el('div', n ? 'Schritte · ' + n : 'Schritte', 'tov-label'));
        if (!steps && sheet && sheet.note) {
            var bad = el('p', sheet.note + ' ', 'pg-none');
            var again = el('button', 'Nochmals lesen', 'td-link'); again.type = 'button';
            again.addEventListener('click', function () { loadSheet(listed); drawProcess(); });
            bad.appendChild(again);
            li.appendChild(bad);
        } else if (!steps) li.appendChild(el('p', n ? 'Die Schritte werden im Brain gelesen …' : 'Der Ablauf wird im Brain gelesen …', 'pg-none pg-reading'));
        else if (!steps.length) li.appendChild(el('p', 'Für diesen Ablauf sind im Brain keine Schritte beschrieben.', 'pg-none'));
        var ol = el('ol', null, 'pv-steps');
        (steps || []).forEach(function (st) {
            var row = el('li', null, 'pv-step pv-' + st.performer);
            row.appendChild(el('span', String(st.order), 'pv-num'));
            var body = el('div', null, 'pv-body');
            body.appendChild(el('strong', st.title, 'pv-step-title'));
            if (st.text && plain(st.text) !== plain(st.title)) body.appendChild(el('p', st.text, 'pv-step-text'));
            if (st.produces) body.appendChild(el('p', 'Ergibt: ' + st.produces, 'pv-step-out'));
            row.appendChild(body);
            var who = el('div', null, 'pv-who');
            var doer = st.performer === 'person' ? (st.owner || 'eine Person')
                : st.performer === 'agent' ? 'Knovas' : 'Knovas bereitet vor';
            who.appendChild(el('span', doer, 'pv-doer'));
            if (st.performer === 'agent_confirmed') who.appendChild(el('span', (st.owner || 'eine Person') + ' gibt frei', 'pv-note'));
            if (REACH[st.effect]) who.appendChild(el('span', REACH[st.effect], 'pv-note pv-reach'));
            row.appendChild(who);
            ol.appendChild(row);
        });
        if (steps && steps.length) li.appendChild(ol);
        log.appendChild(li);
        text.placeholder = x.runnable ? 'Was steht an? Knovas geht nach diesem Ablauf vor …' : 'Fragen Sie Knovas zu diesem Ablauf …';
    }
    function plain(v) { return String(v || '').toLowerCase().replace(/[\s.:;,!?]+$/, '').replace(/\s+/g, ' ').trim(); }
    // What the chat is told with the person's words when they write under a process. Where the Agents service runs
    // processes (SS-1769), the key is enough: the run reads the steps itself. Elsewhere the steps go with it as the
    // sheet read them in the Brain, so the job the chat starts carries the process's own steps as its checklist and
    // the job's page shows where it is in them (the service takes at most 10 items of 200 characters). One line:
    // ``said`` shows the person's words alone.
    var runsOn = false;                                    // GET models says it, read again whenever a sheet opens
    function readRuns(r) { runsOn = r.status === 200 && r.data.process_runs === true; }
    var CHECKLIST_MAX = 10, CHECKLIST_ITEM = 200;
    function processPreamble(x) {
        if (runsOn && x.runnable && x.key) return 'Ablauf «' + x.name + '» (' + x.key + ') aus dem Brain: starte ihn.';
        var where = 'Ablauf «' + x.name + '»' + (x.key ? ' (' + x.key + ')' : '') + ' aus dem Brain (Typ Process' +
            (x.key ? ', key ' + x.key : '') + ')';
        if (!x.runnable) return 'Es geht um den ' + where + ': lies ihn dort.';
        var sheet = sheets[x.id], steps = (sheet && sheet.data && sheet.data.steps) || [];
        var names = steps.map(function (st) { return String(st.title || '').replace(/\s+/g, ' ').trim(); });
        var fit = names.length > 0 && names.length <= CHECKLIST_MAX &&
            names.every(function (n) { return n && n.length <= CHECKLIST_ITEM; });
        return where + ': lies ihn dort und geh nach seinen Schritten und seinem Auftrag vor.' + (!fit ? ''
            : ' Seine Schritte laut Brain: ' + names.map(function (n, i) { return (i + 1) + '. ' + n; }).join('; ') +
              '. Startest du dafür eine Arbeit, gib ihr genau diese Schritte in dieser Reihenfolge als Checkliste mit;' +
              ' sie markiert jeden Schritt, wenn sie ihn beginnt und wenn er erledigt ist.');
    }
    function openProcess(ref) {
        cur = { process: ref };
        openPage('process');
        history.replaceState(null, '', location.pathname + '?ablauf=' + encodeURIComponent(ref) + location.hash);
        var x = processOf(ref);
        if (x) loadSheet(x);                               // a sheet read before shows at once and is read again
        call('GET', modelsApi).then(readRuns);
        drawSide(); drawProcess();
        if (processes === null) loadProcesses();           // opened by its address: the list first, then the sheet
    }

    // -- «Heute»: what waits for the person, the morning brief, the one box -------------------------------------
    var morning = { known: false, process: null, schedule: null, busy: false, note: '' };
    function loadMorning() {
        if (!morningApi) { morning.known = true; return Promise.resolve(); }
        return call('GET', morningApi).then(function (r) {
            morning.known = true;
            if (r.status === 200) { morning.process = r.data.process || null; morning.schedule = r.data.schedule || null; }
            if (cur && cur.today) drawToday();
        });
    }
    function writeBrief(again) {
        if (morning.busy) return;
        morning.busy = true; morning.note = ''; drawToday();
        call('POST', morningApi, again ? { again: true } : {}).then(function (r) {
            morning.busy = false;
            morning.note = r.status === 200 || r.status === 201 ? '' : (r.data.text || 'Der Morgenbrief konnte nicht gestartet werden.');
            listTag = null;
            return pollList();
        }).then(function () { if (cur && cur.today) drawToday(); });
    }
    function sameDay(iso) {
        var d = new Date(iso), n = new Date();
        return !isNaN(d) && d.getFullYear() === n.getFullYear() && d.getMonth() === n.getMonth() && d.getDate() === n.getDate();
    }
    function briefs() {
        return threads.filter(isBrief).sort(function (a, b) { return when(b.created_at) - when(a.created_at); });
    }
    var TITLES = /^(dr|prof|lic|iur|med|phil|rer|pol|oec|publ|nat|mlaw|blaw|ra|dipl|ing|msc|bsc|ma|ba|mba|llm|hsg|eth)$/i;
    function firstName(name) {
        if (!name || name.indexOf('@') >= 0) return '';
        var parts = name.trim().split(/\s+/).filter(function (w) { return !/\.$/.test(w) && !TITLES.test(w); });
        return parts.length > 1 ? parts[0] : '';
    }
    function initials(name) {
        if (!name || name.indexOf('@') >= 0) return (name || '?').charAt(0).toUpperCase();
        var parts = name.trim().split(/\s+/).filter(function (w) { return !/\.$/.test(w) && !TITLES.test(w); });
        if (!parts.length) return name.charAt(0).toUpperCase();
        return (parts[0].charAt(0) + (parts.length > 1 ? parts[parts.length - 1].charAt(0) : '')).toUpperCase();
    }
    function clock(iso) {
        var d = new Date(iso);
        return isNaN(d) ? '' : d.toLocaleTimeString('de-CH', { hour: '2-digit', minute: '2-digit' });
    }
    function comesBy() {
        var sc = morning.schedule;
        if (!sc || !sc.zeit) return '';
        var days = (sc.tage || []).join(', ');
        return 'Er kommt von selbst ' + (days === 'Mo, Di, Mi, Do, Fr' ? 'an jedem Arbeitstag' : 'am ' + days) + ' um ' + sc.zeit + ' Uhr.';
    }
    // What an answer names as its sources: a file shows by its name, a node of the Brain by its key, a process by its
    // name. Six stand, the rest behind «+ N weitere».
    var SOURCES_MAX = 6;
    var BARE_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
    function sourceName(x) {
        var s = String(x), p = null;
        if (BARE_ID.test(s)) return '';                                    // an id says nothing to a person
        if (/^PROC-/.test(s)) p = processOf(s);
        else if (/^STEP-/.test(s)) {                                       // a step stands for its process
            p = (processes || []).filter(function (c) {
                return c.key && s.indexOf('STEP-' + String(c.key).replace(/^PROC-/, '') + '-') === 0;
            }).sort(function (a, b) { return b.key.length - a.key.length; })[0] || null;
        }
        if (p) return 'Ablauf «' + p.name + '»';
        // a file shows by its name: only what ends in a file name with an extension is a path («Bianchi ./. Hartmann» is a name)
        var file = /[\\/]([^\\/]+\.[A-Za-z][A-Za-z0-9]{0,5})$/.exec(s);
        return file && !/\.\/\.|\s[\\/]|[\\/]\s/.test(s) ? file[1] : s;
    }
    function sourcesInto(src, list) {
        src._sources = list;
        src.textContent = '';
        src.appendChild(el('div', 'Quellen', 'chat-sources-label'));
        var seen = {}, all = (list || []).map(sourceName).filter(function (n) { if (!n || seen[n]) return false; seen[n] = 1; return true; });
        all.forEach(function (n, i) {
            var chip = el('div', n, 'chat-source');
            chip.title = n;
            chip.hidden = i >= SOURCES_MAX;
            src.appendChild(chip);
        });
        if (all.length > SOURCES_MAX) {
            var more = el('button', '+ ' + (all.length - SOURCES_MAX) + ' weitere', 'chat-source chat-source-more'); more.type = 'button';
            more.addEventListener('click', function () {
                Array.prototype.forEach.call(src.querySelectorAll('.chat-source[hidden]'), function (n) { n.hidden = false; });
                more.remove();
            });
            src.appendChild(more);
        }
        return src;
    }
    // The processes are read after the page is drawn: a process named by its key gets its name once they are there.
    function nameSources() {
        Array.prototype.forEach.call(log.querySelectorAll('.chat-sources'), function (n) { if (n._sources) sourcesInto(n, n._sources); });
    }
    function sourcesOf(res) {
        if (!res || !(res.sources || []).length) return null;
        return sourcesInto(el('div', null, 'chat-sources'), res.sources);
    }
    function quiet(label, run) {
        var b = el('button', label, 'td-link'); b.type = 'button';
        b.addEventListener('click', run);
        return b;
    }
    // The list of threads carries no result (the service leaves it out there), so a finished brief is read with its
    // own thread, once: undefined while it is read, null when the read failed (asked again after 15 s), else the result.
    var briefRead = {};                     // thread id -> {busy, result, failed}
    function briefResult(t) {
        var got = briefRead[t.id] || (briefRead[t.id] = { busy: false, result: undefined, failed: 0 });
        if (got.result !== undefined) return got.result;
        if (!got.busy && Date.now() - got.failed >= 15000) {
            got.busy = true;
            call('GET', tUrl(t.id)).then(function (r) {
                got.busy = false;
                if (r.status === 200) { got.result = r.data.result || {}; got.failed = 0; }
                else { got.failed = Date.now(); setTimeout(function () { if (cur && cur.today) drawToday(true); }, 15500); }
                if (cur && cur.today) drawToday();
            });
        }
        return got.busy ? undefined : null;
    }
    // A message from «Heute» takes the brief the person has in front of them with it, so «mach Vorschlag 1» is
    // understood: the chat cannot read a thread of another project. A message typed in the chat itself takes today's
    // finished brief with it the same way: asked «Was steht heute an?» there, the chat started two jobs and took three
    // minutes for what «Heute» showed (found 21 Dec 2026). Once per brief and conversation; the brief gets the room
    // the 8000 characters of a message leave, and is cut if it is longer.
    var briefShown = null, BRIEF_ROOM = 7600;          // briefShown: {id, name, text} while «Heute» shows a brief's text
    var briefGiven = null;                              // the last chat/brief pair, in memory too where there is no storage
    function briefOfDay() {                             // today's finished brief, once its text is read (the list read asks)
        var t = briefs().filter(function (x) { return sameDay(x.created_at); })[0] || null;
        var got = t && t.state === 'done' ? briefRead[t.id] : null;
        return got && got.result && got.result.text ? { id: t.id, name: title(t), text: String(got.result.text) } : null;
    }
    function briefKnownTo(chatId, briefId) {
        var pair = chatId + '/' + briefId;
        if (briefGiven === pair) return true;
        try { return localStorage.getItem('knovas.chat.brief') === pair; } catch (e) { return false; }
    }
    function briefFor(value) {
        var here = !!(cur && cur.today), b = here ? briefShown : briefOfDay(), mp = mainProject(), o = mp ? orchOf(mp.key) : null;
        if (!b) return null;
        if (o && !ENDED[o.state] && briefKnownTo(o.id, b.id)) return null;
        var head = (here ? 'Zu «' + b.name + '», den ich auf «Heute» vor mir habe.'
            : 'Zur Kenntnis mein «' + b.name + '» von heute, wie er auf «Heute» steht.') + ' Sein Text:\n<<<\n', tail = '\n>>>';
        var room = BRIEF_ROOM - head.length - tail.length - value.length, body = b.text.replace(/^>>>$/gm, '> > >');
        if (room < 400) return null;
        if (body.length > room) body = body.slice(0, room) + '\n[… gekürzt]';
        return { id: b.id, text: head + body + tail };
    }
    function briefTold(mine, chatId) {
        if (!mine.briefId) return;
        briefGiven = chatId + '/' + mine.briefId;
        try { localStorage.setItem('knovas.chat.brief', briefGiven); } catch (e) { /* no storage */ }
        mine.briefId = null;
    }
    // The one chat: the person's own project MAIN_NAME, open or as a draft.
    function inMain(c) { var mp = mainProject(); return c.draft ? c.name === MAIN_NAME : !!(mp && c.project === mp.key); }
    function drawBrief() {
        briefShown = null;
        if (!listKnown) return null;                                        // nothing is said before the threads are read
        var all = briefs(), today = all.filter(function (t) { return sameDay(t.created_at); })[0] || null;
        var shown = today || all.filter(function (t) { return t.state === 'done'; })[0] || null;
        if (!shown && !(morningApi && morning.process)) return null;       // no brief in this company's Brain
        var res = shown && shown.state === 'done' ? briefResult(shown) : null;      // undefined: being read
        var sec = el('li', null, 'td-sec td-brief');
        var head = el('div', null, 'td-sec-head');
        head.appendChild(el('span', 'Morgenbrief', 'tov-label'));
        if (shown) {
            var d = new Date(shown.created_at);
            head.appendChild(el('span', today ? 'heute, ' + clock(shown.created_at) + ' Uhr'
                : 'vom ' + d.toLocaleDateString('de-CH', { weekday: 'long', day: 'numeric', month: 'long' }), 'td-when'));
        }
        var acts = el('span', null, 'td-acts');
        if (shown) acts.appendChild(quiet('Verlauf', function () { openThread(shown.id); }));
        var can = !!(morningApi && morning.process);
        var good = !!today && today.state === 'done' && !!(res && res.text);
        if (good && can && !morning.busy) acts.appendChild(quiet('Neu schreiben', function () { writeBrief(true); }));
        head.appendChild(acts);
        sec.appendChild(head);
        if (morning.note) sec.appendChild(el('p', morning.note, 'td-note td-bad'));
        // No brief today, or one that did not get finished: one line and one button.
        function offer(line, label, again) {
            var none = el('div', null, 'td-empty');
            none.appendChild(el('p', line));
            if (can) {
                var go = el('button', morning.busy ? 'Knovas beginnt …' : label, 'td-go'); go.type = 'button';
                go.disabled = morning.busy;
                go.addEventListener('click', function () { writeBrief(again); });
                none.appendChild(go);
            }
            sec.appendChild(none);
        }
        if (!today) {
            offer((shown ? 'Der Brief von heute ist noch nicht geschrieben. ' : 'Heute ist noch kein Brief geschrieben. ') + comesBy(),
                  'Jetzt schreiben', false);
        } else if (!ENDED[today.state]) {
            var busy = el('div', null, 'td-writing');
            busy.appendChild(el('p', needsYou(today) ? 'Knovas hat eine Frage zu Ihrem Morgenbrief.'
                : (today.state === 'queued' && waitingText(today)) || 'Knovas schreibt Ihren Morgenbrief …', 'td-writing-line'));
            var steps = el('ol', null, 'ki-checklist');
            (today.checklist || []).forEach(function (c) {
                var li = el('li', c.text, 'ki-step ki-step-' + c.state); li.setAttribute('dir', 'auto');
                steps.appendChild(li);
            });
            if (steps.children.length) busy.appendChild(steps);
            sec.appendChild(busy);
            return sec;
        } else if (today.state === 'done' && res === undefined) {
            var opens = el('div', null, 'td-empty');
            opens.appendChild(el('p', 'Ihr Morgenbrief wird geöffnet …', 'pg-reading'));
            sec.appendChild(opens);
        } else if (today.state === 'done' && res === null) {
            var unread = el('div', null, 'td-empty');
            unread.appendChild(el('p', 'Ihr Morgenbrief ist gerade nicht lesbar.'));
            var again = el('button', 'Nochmals lesen', 'td-go'); again.type = 'button';
            again.addEventListener('click', function () { briefRead[today.id].failed = 0; drawToday(true); });
            unread.appendChild(again);
            sec.appendChild(unread);
        } else if (!good) {
            offer('Der Morgenbrief von heute wurde nicht fertig' + ended(today) + '.', 'Nochmals schreiben', true);
        }
        if (res && res.text) {
            briefShown = { id: shown.id, name: title(shown), text: String(res.text) };
            var body = el('div', null, 'td-brief-text' + (today ? '' : ' is-old'));
            mdInto(body, String(res.text).replace(/^\s*(?:#{1,6}\s*)?(?:\*\*|__)?\s*Morgenbrief\b[^\n]*(?:\n+|$)/, ''));   // its own title line: the card says it
            sec.appendChild(body);
            var src = sourcesOf(res);
            if (src) sec.appendChild(src);
        }
        return sec;
    }
    function todaySig() {
        var jobs = work();
        return JSON.stringify([new Date().toDateString(), new Date().getHours(), listKnown, morning, briefs().slice(0, 3).map(function (t) {
            var got = briefRead[t.id];
            return [t.id, t.state, t.steps, t.end_reason, (t.checklist || []).map(function (c) { return c.state; }).join(''),
                    got ? [got.busy, !!got.failed, got.result && got.result.text ? got.result.text.length : 0] : 0];
        }), jobs.map(function (t) { var q = cardOf(t); return [t.id, t.state, q && q.question_id, t.updated_at]; }),
            (function (o) { var q = cardOf(o); return o ? [o.id, q && q.question_id] : null; })(chatAsks())]);
    }
    function drawToday(force) {
        var sig = todaySig();
        if (!force && cur.sig === sig) return;                 // nothing changed: the person keeps reading undisturbed
        cur.sig = sig;
        var jobs = work(), due = dueNow(), running = jobs.filter(runs), now = new Date(), h = now.getHours();
        log.textContent = '';
        var head = el('li', null, 'td-head');
        head.appendChild(el('p', now.toLocaleDateString('de-CH', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' }), 'td-date'));
        var first = firstName(meName);
        head.appendChild(el('h1', (h < 4 ? 'Guten Abend' : h < 11 ? 'Guten Morgen' : h < 18 ? 'Guten Tag' : 'Guten Abend') +
            (first ? ', ' + first : '') + '.', 'td-hello'));
        var sub = !due.length ? 'Nichts wartet auf Sie.' : due.length === 1 ? 'Eine Frage wartet auf Sie.' : due.length + ' Fragen warten auf Sie.';
        if (running.length) sub += ' Knovas arbeitet an ' + (running.length === 1 ? 'einer Arbeit' : running.length + ' Arbeiten') + '.';
        // before the threads are read once the page claims nothing: not «nichts wartet», not «kein Brief»
        head.appendChild(el('p', listKnown ? sub : 'Knovas sieht nach, was heute ansteht …', 'td-sub' + (listKnown ? '' : ' pg-reading')));
        log.appendChild(head);
        if (due.length) {              // the newest three; the head counts all, the rest stands on «Arbeit»
            log.appendChild(group('Wartet auf Sie', due.slice(0, DUE_MAX).map(jobRow), 'td-sec tov-due', due.length,
                                  due.length > DUE_MAX ? openOverview : null));
        }
        var brief = drawBrief();
        if (brief) log.appendChild(brief);
        var doneDay = jobs.filter(function (t) { return t.state === 'done' && Date.now() - when(t.ended_at || t.updated_at) < 86400000; }).slice(0, 3);
        if (doneDay.length) {
            log.appendChild(group('Seit gestern fertig', doneDay.map(jobRow), 'td-sec'));
        }
        if (demoResetApi) log.appendChild(demoFoot());
        scroller.scrollTop = lastTop;
    }
    // «Demo zurücksetzen» (demo installs only, AIC-E11): the person's own view starts again. The server stops their
    // open threads, hides what came before and starts a fresh brief; the page then loads «Heute» anew. The state lives
    // here, so a redraw of «Heute» while the person decides keeps the question standing.
    var demoReset = { mode: 'idle', note: '' };          // idle | ask | busy
    function demoFoot() {
        var li = el('li', null, 'td-sec td-foot');
        function redraw() { li.replaceWith(demoFoot()); }
        if (demoReset.note) li.appendChild(el('p', demoReset.note, 'td-note td-bad'));
        if (demoReset.mode === 'busy') {
            li.appendChild(el('p', 'Wird zurückgesetzt …', 'td-foot-line pg-reading'));
        } else if (demoReset.mode === 'ask') {
            var row = el('div', null, 'td-foot-ask');
            row.appendChild(el('span', 'Alles Bisherige ausblenden und mit einem frischen Morgenbrief neu beginnen?', 'td-foot-line'));
            var acts = el('span', null, 'td-acts');
            acts.appendChild(quiet('Zurücksetzen', function () {
                demoReset.mode = 'busy'; demoReset.note = ''; redraw();
                call('POST', demoResetApi, {}).then(function (r) {
                    if (r.status === 200 && r.data.ok) {
                        try {                            // this browser's own marks of the morning: unread again
                            ['knovas.chat.brief', 'knovas.chat.seen'].forEach(function (k) { localStorage.removeItem(k); });
                            Object.keys(localStorage).filter(function (k) { return k.indexOf('kn-mail-') === 0; })
                                .forEach(function (k) { localStorage.removeItem(k); });
                        } catch (e) { /* no storage */ }
                        location.assign(location.pathname);
                        return;
                    }
                    demoReset.mode = 'idle'; demoReset.note = 'Das Zurücksetzen hat nicht geklappt.';
                    if (li.isConnected) redraw(); else if (cur && cur.today) drawToday(true);
                });
            }));
            acts.appendChild(quiet('Abbrechen', function () { demoReset.mode = 'idle'; redraw(); }));
            row.appendChild(acts);
            li.appendChild(row);
        } else {
            li.appendChild(quiet('Demo zurücksetzen', function () { demoReset.mode = 'ask'; demoReset.note = ''; redraw(); }));
        }
        return li;
    }
    function openToday() {
        cur = { today: true, sig: null };
        openPage('today');
        text.placeholder = ASK;
        history.replaceState(null, '', location.pathname + location.hash);
        drawSide(); drawToday(true);
        if (!morning.known) loadMorning();
    }

    // The threads the orchestrator started, below its chat (Siran, 23 Dec 2026: "the threads in the chat start filling
    // up the screen"). A card stands only for what is open: every thread that has a question, then the newest that run,
    // CARDS_MAX together. All others are one line that counts them; it opens their newest FOLD_MAX as rows.
    var CARDS_MAX = 3, FOLD_MAX = 8, foldOpen = false;
    // Running threads stand in the order they were started: updated_at moves with every step, and the cards with it.
    function foldThreads(subs) {                            // subs: last changed first
        var asks = subs.filter(function (t) { return !!cardOf(t) && !ENDED[t.state]; });
        var busy = subs.filter(function (t) { return !ENDED[t.state] && asks.indexOf(t) < 0; })
            .sort(function (a, b) { return when(b.created_at) - when(a.created_at); });
        var cards = asks.concat(busy.slice(0, Math.max(0, CARDS_MAX - asks.length)));
        return { cards: cards, rest: subs.filter(function (t) { return cards.indexOf(t) < 0; }) };
    }
    function countThreads(rest) {
        function n(state) { return rest.filter(function (t) { return t.state === state; }).length; }
        var done = n('done'), failed = n('failed'), stopped = n('stopped'), busy = rest.length - done - failed - stopped;
        return [[busy, busy === 1 ? 'läuft' : 'laufen'], [done, 'fertig'], [failed, 'abgebrochen'], [stopped, 'angehalten']]
            .filter(function (x) { return x[0]; }).map(function (x) { return x[0] + ' ' + x[1]; }).join(' · ');
    }
    function threadCard(t, cls) {
        var c = el('button', null, cls); c.type = 'button';
        var n = el('span', title(t), 'chat-thread-title'); n.setAttribute('dir', 'auto'); n.title = title(t);
        c.appendChild(n);
        var how = stand(t);
        c.appendChild(el('span', how[0], 'chat-thread-state ' + how[1]));
        c.addEventListener('click', function () { openThread(t.id); });
        return c;
    }
    function threadCards(orchId) {
        var subs = threads.filter(function (t) { return t.started_by === orchId && t.kind !== 'orch'; })
            .sort(function (a, b) { return when(b.updated_at || b.created_at) - when(a.updated_at || a.created_at); });
        if (!subs.length) return null;
        var parts = foldThreads(subs), li = el('li', null, 'chat-threads');
        parts.cards.forEach(function (t) { li.appendChild(threadCard(t, 'chat-thread-card')); });
        if (!parts.rest.length) return li;
        var fold = el('button', null, 'chat-fold'); fold.type = 'button';
        fold.setAttribute('aria-expanded', foldOpen ? 'true' : 'false');
        fold.appendChild(svg(['M9 6l6 6-6 6'], 'chat-fold-icon'));
        fold.appendChild(el('span', (parts.cards.length ? 'Weitere Arbeiten: ' : 'Arbeiten: ') + countThreads(parts.rest)));
        fold.addEventListener('click', function () {
            foldOpen = !foldOpen; drawThreadCards(); toBottom();     // at the end of the chat the rows come into view
        });
        li.appendChild(fold);
        if (foldOpen) {
            var list = el('div', null, 'chat-fold-list');
            parts.rest.slice(0, FOLD_MAX).forEach(function (t) { list.appendChild(threadCard(t, 'chat-fold-row')); });
            if (parts.rest.length > FOLD_MAX) {
                var all = el('button', 'alle ansehen', 'mp-more'); all.type = 'button';
                all.addEventListener('click', openOverview);
                list.appendChild(all);
            }
            li.appendChild(list);
        }
        return li;
    }

    // The person's projects come from the Brain and can take seconds. Until they are read once nothing is created:
    // a chat project made in that gap would be a second «Knovas-Chat». A failed first read is asked again by itself.
    function loadProjects() {
        if (projectsBusy) return projectsBusy;
        projectsBusy = call('GET', projectsApi).then(function (r) {
            projectsBusy = null;
            if (r.status === 200) { projects = r.data.projects || []; projectsKnown = true; say('[data-chat-side-error]', ''); }
            else {
                say('[data-chat-side-error]', r.data.text || 'Die Chats sind gerade nicht lesbar.');
                if (!projectsKnown) setTimeout(loadProjects, 8000);
            }
            drawSide();
            if (cur && cur.today) drawToday();     // the chat's own question shows once its project is known
            // a chat opened by its address stands there before its project is read: its name comes now
            if (cur && cur.id && cur.thread && cur.thread.kind === 'orch') $('[data-chat-title]').textContent = projectName(cur.thread.project);
        });
        return projectsBusy;
    }
    function pollList() {
        clearTimeout(listTimer);
        return call('GET', chatApi, null, listTag).then(function (r) {
            if (r.status === 200) {
                listKnown = true;
                listTag = r.etag; threads = r.data.threads || [];
                // today's finished brief is read once, also where «Heute» is not open: the chat takes it with a message
                var day = briefs().filter(function (x) { return sameDay(x.created_at); })[0];
                if (day && day.state === 'done' && !briefRead[day.id]) briefResult(day);
                drawSide(); drawThreadCards();
                if (cur && cur.overview) drawOverview();
                if (cur && cur.today) drawToday();
            }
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
        call('GET', modelsApi).then(function (r) {
            readRuns(r);
            if (r.status !== 200 || !isAdmin) return;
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
        if (!cur || cur.draft) return;             // a draft sends the choice with its first message
        var id = cur.id;
        if (!id) {                                 // on a page the box sends to the chat: the choice is the chat's
            var mp = mainProject(), o = mp ? orchOf(mp.key) : null;
            id = o && !ENDED[o.state] ? o.id : null;
        }
        if (!id) return;
        call('PATCH', cUrl(id, '/model'), { model: modelSel.value, effort: effortSel.value || undefined }).then(function (r) {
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
        main.removeAttribute('data-view');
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
    // From «Heute» or a process the box sends to the one chat: open it, with what the list already knows of it (its
    // open card), so the message goes where a typed answer would go.
    function toChat(preamble) {
        var mp = mainProject(), o = mp ? orchOf(mp.key) : null;
        openNew();
        if (o && cur.id === o.id) { cur.kind = 'orch'; cur.project = o.project; cur.thread = o; cur.card = cardOf(o); }
        if (preamble) cur.preamble = preamble;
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
    // Only an open thread is read again. A page («Heute», «Arbeit», a process, an artifact) has no id: asking for it
    // was a request for a thread «undefined» every 3 s and the line «Der Chat ist nicht lesbar.» (found 20 Dec 2026).
    function scheduleOpen() {
        clearTimeout(openTimer);
        if (!cur || cur.draft || !cur.id) return;
        openTimer = setTimeout(refreshOpen, document.hidden ? 60000 : 3000);
    }
    function refreshOpen() {
        var mine = cur;
        if (!mine || mine.draft || !mine.id) return;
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
            if (t.steps !== mine.steps || left) { mine.steps = t.steps; loadTranscript(); } else { drawJobSteps(t); drawPending(t); }
            drawCard(t);
        }).then(scheduleOpen, scheduleOpen);
    }
    function drawHead(t) {
        $('[data-chat-title]').textContent = t.kind === 'orch' ? projectName(t.project) : title(t);
        // The chat itself waits for the next message all the time: that is not something that waits for the person.
        var st = $('[data-chat-state]'), due = needsYou(t) && !(t.kind === 'orch' && cardOf(t).kind === 'message');
        var quiet = t.kind === 'orch' && !due && !ENDED[t.state] && !(t.state === 'queued' && waitingText(t));
        var asking = !due && t.kind !== 'orch' && !!cardOf(t) && !ENDED[t.state];
        st.textContent = quiet ? '' : due ? 'wartet auf Sie' : asking ? 'wartet auf eine Antwort' : (t.state === 'queued' && waitingText(t)) ||
            ((STATES[t.state] || '') + (reasonText(t.end_reason) ? ' · ' + reasonText(t.end_reason) : ''));
        st.setAttribute('data-state', due ? 'due' : t.state);
        var running = t.state === 'running' || t.state === 'queued';
        show($('[data-chat-stop]'), running);
        show($('[data-chat-send]'), true);
        text.placeholder = t.kind === 'orch' ? 'Nachricht an Knovas …' : 'Nachricht zu dieser Arbeit …';
    }
    // An agent often opens its answer with the word «Ergebnis:» or a heading «Ergebnis»; the label above says it already.
    function withoutResultWord(value) {
        var rest = String(value || '').replace(/^\s*(?:#{1,6}[ \t]*)?(\*\*|__)?[ \t]*Ergebnis[ \t]*(?:\1)?[ \t]*(?::[ \t]*(?:\1)?[ \t]*|\n+)/, '');
        return rest === value ? value : rest.charAt(0).toUpperCase() + rest.slice(1);
    }
    // What a page put before the person's words (a process, a finished job) shows as a quiet line under them.
    function said(value) {
        var b = /^(Zu|Zur Kenntnis mein) «(Morgenbrief[^»]*)»[^\n]*\n<<<\n[\s\S]*?\n>>>\n\n([\s\S]*)$/.exec(String(value || ''));
        if (b) return { text: b[3], about: (b[1] === 'Zu' ? 'zum ' : 'mit dem ') + b[2] };
        var m = /^((?:Es geht um den )?Ablauf|Es geht um die beendete Arbeit) «([^»]*)»[^\n]*\n\n([\s\S]*)$/.exec(String(value || ''));
        if (!m) return { text: value, about: null };
        return { text: m[3], about: (/Arbeit$/.test(m[1]) ? 'zur Arbeit «' : 'nach dem Ablauf «') + m[2] + '»' };
    }
    // A job's own steps stand at the top of its page like a process sheet: what is done, where Knovas is, what comes.
    // Each step shows as the job ticked it, also when the job is finished: a job that runs a process from the Brain
    // carries all its steps, and those a person does next («Durchsicht», «Antwort senden») are not done because the
    // job ended. A finished job that ticked nothing claims nothing per step.
    function processNamed(t) {
        var keys = String((t && t.goal) || '').match(/PROC-[A-Za-z0-9_-]+/g) || [];
        return (processes || []).filter(function (x) { return x.key && keys.indexOf(x.key) >= 0; })[0] || null;
    }
    function drawJobSteps(t) {
        var old = log.querySelector('.job-steps'), list = (t && t.kind === 'task' && t.checklist) || [];
        if (!list.length) { if (old) old.remove(); return; }
        var over = t.state === 'done', off = !over && !!ENDED[t.state], at = stepOf(t);
        var ticked = list.filter(function (c) { return c.state === 'done'; }).length;
        var li = el('li', null, 'pv-steps-wrap job-steps'), head = el('div', null, 'job-steps-head');
        head.appendChild(el('span', over && ticked === list.length ? (ticked === 1 ? 'Der Schritt ist erledigt' : 'Alle ' + ticked + ' Schritte erledigt')
            : over && ticked ? ticked + ' von ' + list.length + ' Schritten erledigt'
            : !at || over ? list.length + (list.length === 1 ? ' Schritt' : ' Schritte')
            : (off ? 'Beendet bei Schritt ' : 'Schritt ') + at.at + ' von ' + at.of, 'tov-label'));
        var x = processNamed(t);
        if (x) {
            var b = el('button', 'Ablauf «' + x.name + '»', 'job-steps-proc'); b.type = 'button';
            b.addEventListener('click', function () { openProcess(x.key || x.id); });
            head.appendChild(b);
        }
        li.appendChild(head);
        var ol = el('ol', null, 'pv-steps');
        list.forEach(function (c, i) {
            var state = over && c.state === 'current' ? 'open' : c.state;      // nothing is in work once the job is finished
            var row = el('li', null, 'pv-step job-step job-step-' + state);
            if (state === 'current' && !off) row.setAttribute('aria-current', 'step');
            row.appendChild(el('span', state === 'done' ? '' : String(i + 1), 'pv-num'));
            var name = el('span', c.text, 'pv-step-title'); name.setAttribute('dir', 'auto');
            row.appendChild(name);
            ol.appendChild(row);
        });
        li.appendChild(ol);
        if (old) old.replaceWith(li); else log.insertBefore(li, log.firstChild);
    }
    function drawPanel(t) {
        var goal = $('[data-chat-goal]');
        if (goal) { goal.textContent = t.kind === 'task' && t.goal ? t.goal : ''; show(goal.parentNode, !!goal.textContent); }
        var ol = $('[data-chat-checklist]'); ol.textContent = '';
        (t.kind === 'task' ? [] : t.checklist || []).forEach(function (c) {
            var li = el('li', c.text, 'ki-step ki-step-' + c.state); li.setAttribute('dir', 'auto');
            if (c.state === 'current') li.setAttribute('aria-current', 'step');
            ol.appendChild(li);
        });
        // the model by the name the choice in the box shows («Opus 5.5»), not by its key
        var named = function (id) { return modelLabel(models.filter(function (m) { return m.key === id; })[0] || { key: id }); };
        var used = (t.models_used || []).map(function (m) { return named(m.model); }).join(', ');
        $('[data-chat-cost]').textContent = !isAdmin ? '' : 'CHF ' + Number(t.spent_chf || 0).toFixed(2) + ' · ' + t.steps +
            ' Modellschritte' + (used ? ' · ' + used : (t.model ? ' · ' + named(t.model) : ''));
        show($('[data-chat-panel]'), true);
    }

    function bubble(who, value, note) {
        var li = el('li', null, 'chat-msg chat-msg-' + who);
        if (who === 'model') {
            var div = el('div', null, 'chat-md'); div.setAttribute('dir', 'auto');
            div.innerHTML = window.KnovasMarkdown.render(value || '');    // escaped first in markdown.js
            tidyTables(div);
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
            var held = onFold();
            log.textContent = '';
            drawJobSteps(mine.thread);
            // a chat's first question is the goal it was started with, never a step of its own
            var first = window.KnovasChatEcho.personGoal(mine.thread);
            if (first) { var f = said(first); log.appendChild(bubble('person', f.text, f.about)); }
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
                    var own = s.from === 'person' ? said(s.text) : null;
                    log.appendChild(bubble(own ? 'person' : 'orch', own ? own.text : s.text,
                                           own ? own.about : (s.sender_thread && mine.kind === 'orch'
                                               ? 'Rückfrage aus einer Arbeit' : 'vom Knovas-Chat')));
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
            var answer = null;
            if (res && res.text) {
                answer = bubble('model', withoutResultWord(res.text));
                answer.classList.add('chat-result');
                answer.insertBefore(el('div', 'Ergebnis', 'tov-label chat-result-label'), answer.firstChild);
                log.appendChild(answer);
                if ((res.sources || []).length) log.appendChild(sourcesInto(el('li', null, 'chat-sources'), res.sources));
            }
            if (mine.thread) threadArtifacts(mine.thread);
            drawPending(mine.thread);
            drawThreadCards(held);
            if (mine.attached && mine.preamble) log.appendChild(mine.attached);
            // A finished job opens where its answer begins, not at its end; a conversation follows its last line.
            if (answer && n === 1 && ENDED[mine.thread.state]) {
                stick = false;
                lastTop = scroller.scrollTop = Math.max(0, answer.getBoundingClientRect().top - log.getBoundingClientRect().top - 12);
            } else toBottom();
        });
    }
    function onFold() { return !!document.activeElement && document.activeElement.classList.contains('chat-fold'); }
    function drawThreadCards(kept) {                        // kept: the log was emptied while the fold line had the focus
        // the list is drawn anew every few seconds while something runs: the keyboard stays on the line that folds
        var held = kept || onFold();
        Array.prototype.forEach.call(log.querySelectorAll('.chat-threads:not(.chat-arts)'), function (n) { n.remove(); });
        if (!cur || cur.kind !== 'orch' || !cur.id) return;
        var cards = threadCards(cur.id);
        if (!cards) return;
        var pend = log.querySelector('.chat-pending');
        if (pend) log.insertBefore(cards, pend); else log.appendChild(cards);
        var line = held && cards.querySelector('.chat-fold');
        if (line) line.focus({ preventScroll: true });
    }
    function drawPending(t) {
        Array.prototype.forEach.call(log.querySelectorAll('.chat-pending'), function (n) { n.remove(); });
        drawEcho(t);
        if (!t) return;
        (t.messages || []).forEach(function (m) {
            var own = said(m.text);
            var li = bubble('person', own.text, m.status === 'discarded' ? 'nicht mehr gelesen' : own.about);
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
        // A finished job takes no more messages: what is typed under it goes to the chat, with the job named.
        cur.over = !!ENDED[t.state];
        show(composer, true);
        if (cur.over) { setComposer(true, ''); text.placeholder = 'Diese Arbeit ist beendet. Was soll Knovas als Nächstes tun?'; }
        else if (FREE(q) && !asksChat(t)) { setComposer(true, ''); text.placeholder = 'Ihre Antwort …'; }   // a free question: answer below, like Claude
        else if (q && q.kind !== 'message') { setComposer(false, ''); show(composer, false); }   // the card is the one thing to answer
        else setComposer(true, '');
        cur.card = q;
        if (!q || q.kind === 'message') { card.textContent = ''; show(card, false); card.removeAttribute('data-q'); return; }
        // A job the chat started asks the chat (asksChat): the question is shown here and answered there, in one place.
        // Answered here too, the chat asked the person the same thing again after the job had gone on (20 Dec 2026).
        if (!cur.over && asksChat(t)) {
            setComposer(false, ''); show(composer, false);
            if (card.getAttribute('data-q') === 'chat:' + q.question_id) return;
            card.textContent = ''; card.setAttribute('data-q', 'chat:' + q.question_id); show(card, true);
            card.appendChild(el('p', q.question || 'Knovas hat eine Rückfrage zu dieser Arbeit.', 'ki-card-question'));
            card.appendChild(el('p', 'Der Knovas-Chat klärt diese Rückfrage: er beantwortet sie oder fragt Sie dort.', 'ki-card-note'));
            var toIt = el('button', 'Zum Chat', 'td-go ki-card-go'); toIt.type = 'button';
            toIt.addEventListener('click', openNew);
            card.appendChild(toIt);
            toBottom();
            return;
        }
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
        }, { threadId: mine.id, reason: reasonText(q.reason) || STATES[q.reason] });
        toBottom();
    }

    function nameFrom(value) {
        var words = value.replace(/\s+/g, ' ').trim().split(' ').slice(0, 7).join(' ');
        return (words.length > 60 ? words.slice(0, 60) + '…' : words) || 'Neuer Chat';
    }
    function ensureProject(mine, value) {
        if (mine.project) return Promise.resolve(true);
        // A message sent before the projects and threads were read waits for them: the chat project that is there is
        // used, and none is created while it is not known whether one is there.
        return Promise.all([projectsKnown ? null : loadProjects(), listKnown ? null : pollList()]).then(function () {
            if (!projectsKnown) { say('[data-chat-error]', 'Der Chat ist gerade nicht erreichbar. Bitte senden Sie gleich nochmals.'); return false; }
            var mp = mine.name === MAIN_NAME ? mainProject() : null;
            if (mp) { mine.project = mp.key; return true; }
            return call('POST', projectsApi, { name: mine.name || nameFrom(value) }).then(function (r) {
                if (r.status !== 201) { say('[data-chat-error]', r.data.text || 'Der Chat wurde nicht angelegt.'); return false; }
                projects.unshift(r.data);
                mine.project = r.data.key;
                mine.fresh = true;                 // written to the Brain a moment ago
                drawSide();
                return true;
            });
        });
    }
    function send(value, retried) {
        var mine = cur;
        if (mine.draft) {
            return ensureProject(mine, value).then(function (ok) {
                if (!ok) return false;
                var o = orchOf(mine.project);
                if (o && !ENDED[o.state]) {            // the chat is there already (the draft opened before it was known)
                    if (!cur || cur.id !== o.id) openThread(o.id);
                    cur.kind = 'orch'; cur.project = o.project; cur.thread = cur.thread || o; cur.card = cur.card || cardOf(o);
                    cur.preamble = mine.preamble; cur.attached = mine.attached; cur.briefId = mine.briefId;
                    if (mine.briefId && briefKnownTo(o.id, mine.briefId)) { cur.preamble = ''; cur.briefId = null; }   // it has that brief
                    return send(value, retried);
                }
                var body = { project: mine.project, kind: 'orch', goal: (mine.preamble ? mine.preamble + '\n\n' : '') + value };
                if (isAdmin && modelSel.value) { body.model = modelSel.value; if (effortSel.value) body.effort = effortSel.value; }
                return call('POST', chatApi, body).then(function (r) {
                    if (r.status === 201) { echo[r.data.id] = value; briefTold(mine, r.data.id); listTag = null; pollList(); openThread(r.data.id); return true; }
                    // busy or briefly down (429, 5xx), or a project written a moment ago that the service does not
                    // know yet (403): try again by itself, up to 3 times
                    if ((r.status === 429 || r.status >= 500 || (r.status === 403 && mine.fresh)) && (mine.tries = (mine.tries || 0) + 1) <= 3) {
                        say('[data-chat-error]', 'Einen Moment, der Chat startet gleich …', true);
                        return new Promise(function (ok) { setTimeout(ok, 6000); }).then(function () {
                            return cur === mine ? send(value, retried) : false;      // the person opened something else meanwhile: nothing goes there
                        });
                    }
                    if (r.data.reason === 'orchestrator_exists') { listTag = null; pollList().then(function () { openProject(mine.project); }); }
                    // the new chat is written, the service still does not start it: said as it is, not as «gehört nicht Ihnen»
                    say('[data-chat-error]', r.status === 403 && mine.fresh ? 'Der neue Chat startet gerade nicht. Bitte senden Sie in einer Minute nochmals.'
                        : r.data.text || 'Der Chat wurde nicht gestartet.');
                    return false;
                });
            });
        }
        var q = mine.card;
        var seen = q && q.kind === 'message' ? q.question_id : null;
        var full = (mine.preamble ? mine.preamble + '\n\n' : '') + value;
        return call('POST', cUrl(mine.id, '/messages'), { text: full, seen_question_id: seen }).then(function (r) {
            if (r.status === 202 || r.status === 200) { echo[mine.id] = value; briefTold(mine, mine.id); mine.preamble = ''; say('[data-chat-error]', ''); mine.tag = null; refreshOpen(); listTag = null; return true; }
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
    // The box grows with its text. While it is not on the page (a chat is opening) it has no height to measure:
    // then it keeps its own one line instead of being set to nothing (sent from «Heute» or a sheet, it stayed squashed).
    function grow() { text.style.height = 'auto'; var h = text.scrollHeight; text.style.height = h ? Math.min(h, 224) + 'px' : ''; }
    text.addEventListener('input', grow);
    composer.addEventListener('submit', function (ev) {
        stick = true;
        ev.preventDefault();
        var value = text.value.trim();
        if (!value) return;
        if (!cur || cur.loading) openNew();
        else if (cur.today) { var with_ = briefFor(value); toChat(with_ ? with_.text : ''); cur.briefId = with_ ? with_.id : null; }
        else if (cur.overview || cur.processes) toChat('');
        else if (cur.process) { var about = processOf(cur.process); toChat(about ? processPreamble(about) : ''); }
        else if (cur.over && cur.thread) toChat('Es geht um die beendete Arbeit «' + title(cur.thread) + '».');
        setComposer(false, 'wird gesendet …');
        var fq = cur && !cur.draft && FREE(cur.card) && !(cur.thread && asksChat(cur.thread)) ? cur.card : null;
        if (!fq && cur.kind === 'orch' && !cur.preamble && !cur.briefId && inMain(cur)) {
            var day = briefFor(value);                  // to the one chat with nothing else before it: today's brief, once
            if (day) { cur.preamble = day.text; cur.briefId = day.id; }
        }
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
    $('[data-chat-today]').addEventListener('click', openToday);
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
        if (!window.confirm('Neues Gespräch beginnen? Das bisherige und was Knovas daraus erledigt hat, bleibt unter «Arbeit».'))  { wantWelcome = false; return; }
        var old = cur;
        call('POST', tUrl(old.id, '/stop'), {}).then(function () {
            clearTimeout(openTimer);
            cur = { project: old.project, kind: 'orch', draft: true, name: MAIN_NAME };
            reset(true); history.replaceState(null, '', location.pathname); listTag = null; pollList(); drawSide(); text.focus();
            welcome();
        });
    });
    $('[data-chat-stop]').addEventListener('click', function () {
        if (!cur || cur.draft || !cur.id) return;
        call('POST', tUrl(cur.id, '/stop'), {}).then(function () { cur.tag = null; refreshOpen(); listTag = null; pollList(); });
    });
    $('[data-chat-reads]').addEventListener('toggle', function () {
        if (!this.open || !cur || cur.draft || !cur.id) return;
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
    window.addEventListener('hashchange', function () { drawSide(); });
    window.KnovasChat = {
        openNamed: function (name, hint) {
            bringIn(name === 'Brain Builder' ? 'Brain Builder: Datenflüsse, Datenzugriff, Personen und Agenten dieses Mandanten. Ändere nichts ohne meine Bestätigung.' : '', '', null, hint);
        },
        compose: function (name, preamble, prefill, shown) { bringIn(preamble, prefill, shown); },
        openNew: openNew,
        side: function () { drawSide(); },
        // Over «Link» and «Brain» the box belongs to the chat, never to a page (shell.js).
        toChat: function () { if (!cur || cur.today || cur.overview || cur.processes || cur.process || cur.loading) toChat(''); }
    };
    $('[data-chat-new]').addEventListener('click', function () { text.placeholder = 'Nachricht an Knovas …'; });

    document.addEventListener('visibilitychange', function () { if (!document.hidden) { pollList(); if (cur && !cur.draft && cur.id) refreshOpen(); } });
    loadModels();
    var avatar = root.querySelector('.shell-avatar');
    if (avatar && meName) avatar.textContent = initials(meName);
    var q = new URLSearchParams(location.search);       // read before a page rewrites the address
    // The page opens on «Heute» unless the address names something else. That opens as soon as what it needs is read:
    // a process at once (it reads itself), a job, an artifact or «Arbeit» with the threads (the Agents service), the
    // chat with the person's projects too. The projects come from the Brain and take seconds while a job reads there:
    // a job's page opened by its address stood empty for 18 s behind them (found 21 Dec 2026).
    var asked = ['artefakt', 'thread', 'threads', 'arbeit', 'ablauf', 'ablaeufe', 'chat'].filter(function (k) { return q.get(k); })[0] || '';
    if (!cur) { if (asked) { cur = { loading: true }; reset(false); show($('[data-chat-head]'), false); show(composer, false); } else openToday(); }
    // What the address names opens once, and only while nothing else was opened meanwhile (by the person or the shell).
    function opensNow(k) { if (asked !== k || !cur || !cur.loading) return false; asked = ''; return true; }
    if (opensNow('ablauf')) openProcess(q.get('ablauf')); else if (opensNow('ablaeufe')) openProcesses();
    loadProcesses();
    var listed = pollList().then(function () {
        pollArtifacts();
        if (opensNow('artefakt')) openArtifact(q.get('artefakt'));
        else if (opensNow('thread')) openThread(q.get('thread'));
        else if (opensNow('threads') || opensNow('arbeit')) openOverview();
    });
    Promise.all([loadProjects(), listed]).then(function () {
        // the chat, also for a draft that was opened before it was known which chat is there
        if (opensNow('chat') || (cur && cur.draft && !cur.id && !cur.preamble)) openNew();
        else if (cur && cur.today) drawToday(true);
    });
})();
