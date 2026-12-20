/* «Indexierung» in the Builder (SS-1718, Siran 20 Dec 2026): manage document indexing and see its speed and health.
 *
 * shell.js draws the step and hands this file its helpers (window.KnovasIndexing.draw(ctx)). Seven tabs, one thing
 * each: «Alle Komponenten» (every component that moves data, signed or enrolled, and whether the Brain knows it),
 * «Quellen» (folders, tempo, time window), «Lauf» (start, stop, progress), «Tempo» (documents per minute over six
 * hours), «Zustand» (verdict, checks, why documents are missing, support bundle), «Datei finden», «Verlauf».
 * Reads GET /builder/api/indexing/state; writes go to the same API at once (no second person, Siran 20 Dec 2026),
 * each after a card that says what happens.
 */
(function () {
    'use strict';
    var API = '/builder/api/indexing';
    var TABS = [['komponenten', 'Alle Komponenten'], ['quellen', 'Quellen'], ['lauf', 'Lauf'], ['tempo', 'Tempo'],
                ['zustand', 'Zustand'], ['datei', 'Datei finden'], ['verlauf', 'Verlauf']];
    var state = null, loading = null, sub = 'komponenten', lastQuery = '', found = null, logRows = null;

    function num(v) { return v === null || v === undefined ? '–' : String(Math.round(v)).replace(/\B(?=(\d{3})+(?!\d))/g, ' '); }
    function when(iso) {
        if (!iso) return '–';
        var d = new Date(iso); if (isNaN(d)) return String(iso);
        return d.toLocaleString('de-CH', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
    }
    function ago(iso) {
        if (!iso) return null;
        var s = (Date.now() - new Date(iso).getTime()) / 1000;
        if (isNaN(s)) return null;
        if (s < 90) return 'vor ' + Math.max(1, Math.round(s)) + ' s';
        if (s < 5400) return 'vor ' + Math.round(s / 60) + ' min';
        if (s < 172800) return 'vor ' + Math.round(s / 3600) + ' h';
        return 'vor ' + Math.round(s / 86400) + ' Tagen';
    }
    function duration(sec) {
        if (sec === null || sec === undefined) return null;
        if (sec < 90) return Math.round(sec) + ' s';
        if (sec < 5400) return Math.round(sec / 60) + ' min';
        return (sec / 3600).toFixed(1).replace('.', ',') + ' h';
    }

    function load(ctx, again) {
        if (state && !again) return Promise.resolve(state);
        if (loading) return loading;
        loading = ctx.get(API + '/state').then(function (r) {
            loading = null;
            state = r.status === 200 ? r.data : { error: r.status === 403 ? (r.data.error || 'Nur für Administratoren.')
                                                     : (r.data.error || 'Die Indexierung konnte nicht gelesen werden.') };
            return state;
        });
        return loading;
    }

    function draw(ctx) {
        sub = ctx.sub && TABS.some(function (t) { return t[0] === ctx.sub; }) ? ctx.sub : sub;
        var el = ctx.el, body = ctx.body;
        body.textContent = '';
        var nav = el('nav', null, 'ix-tabs'); nav.setAttribute('role', 'tablist');
        TABS.forEach(function (t) {
            if (state && !state.connector && (t[0] === 'quellen' || t[0] === 'datei')) return;
            var b = ctx.button(t[1], 'ix-tab', function () { ctx.go('#builder/indexierung/' + t[0]); });
            b.setAttribute('role', 'tab'); b.setAttribute('aria-selected', t[0] === sub ? 'true' : 'false');
            nav.appendChild(b);
        });
        body.appendChild(nav);
        var pane = el('div', null, 'ix-pane'); body.appendChild(pane);
        if (!state) { pane.appendChild(el('p', 'Wird gelesen …', 'bb-muted')); load(ctx).then(function () { draw(ctx); }); return; }
        if (state.error) { pane.appendChild(el('p', state.error, 'bb-error')); return; }
        var c = Object.create(ctx); c.pane = pane;
        ({ komponenten: drawComponents, quellen: drawSources, lauf: drawRun, tempo: drawTempo, zustand: drawHealth,
           datei: drawFind, verlauf: drawLog })[sub](c);
        var foot = el('p', null, 'bb-foot');
        foot.appendChild(el('span', 'Live vom Knovas Connector. '));
        foot.appendChild(ctx.button('Neu lesen', 'bb-link', function () { state = null; logRows = null; draw(ctx); }));
        body.appendChild(foot);
    }
    function head(c, title, note) {
        var s = c.el('section', null, 'bb-section');
        s.appendChild(c.el('h2', title));
        if (note) s.appendChild(c.el('p', note, 'bb-muted'));
        c.pane.appendChild(s);
        return s;
    }
    function tile(c, into, label, value, note, level) {
        var t = c.el('div', null, 'ix-tile' + (level ? ' ix-' + level : ''));
        t.appendChild(c.el('div', label, 'ix-tile-label'));
        t.appendChild(c.el('div', value, 'ix-tile-value'));
        if (note) t.appendChild(c.el('div', note, 'ix-tile-note'));
        into.appendChild(t);
    }
    // A write: a card that says what happens, then the call; the state is read again afterwards.
    function act(c, title, lines, url, payload) {
        var k = c.card(title), ul = c.el('ul', null, 'bb-card-lines');
        lines.forEach(function (l) { ul.appendChild(c.el('li', l)); });
        k.content.appendChild(ul);
        k.bar.appendChild(c.button('Abbrechen', 'bb-btn', c.closeCard));
        var yes = c.button('Ausführen', 'bb-btn bb-btn-main', function () {
            yes.disabled = true; k.fail('');
            c.post(url, payload || {}).then(function (r) {
                if (c.ok(r)) { c.closeCard(); state = null; logRows = null; flash(c, r.data.text); load(c, true).then(function () { draw(c); }); return; }
                yes.disabled = false; k.fail(r.data.error || ('Nicht ausgeführt (' + r.status + ').'));
            });
        });
        k.bar.appendChild(yes);
    }
    var flashText = '';
    function flash(c, text) { flashText = text || ''; }

    /* ---------------------------------------------------------------- Alle Komponenten */
    function inBrain(c, comp) {
        var sites = (c.linkMap && c.linkMap.sites) || [];
        if (!c.linkMap || !c.linkMap.brain) return null;
        var name = String(comp.name || '').toLowerCase();
        return sites.some(function (s) {
            return (s.components || []).concat(s.link ? [s.link] : []).some(function (b) {
                return (comp.kind && b.kind === comp.kind) || String(b.name || '').toLowerCase() === name;
            });
        });
    }
    function drawComponents(c) {
        var s = head(c, 'Alle Komponenten', 'Was Daten ins Brain bringt oder herausholt: angemeldete und signierte Komponenten, mit ihrem Zustand.');
        var rows = [];
        if (state.connector) {
            var run = state.run || {}, tp = state.throughput || {};
            rows.push({ name: 'Knovas Connector', how: 'Dateiablage', dir: 'hinein', kind: 'knovas_connector',
                        level: (state.verdict || {}).level, stateText: run.label || 'nicht erreichbar',
                        rate: tp.per_minute, last: tp.last_success_at, signed: null, open: 'lauf' });
        }
        (c.overview && c.overview.components || []).forEach(function (k) {
            var lvl = { online: 'ok', degraded: 'warn', offline: 'bad', paused: 'off', pending: 'warn', revoked: 'off' }[k.state] || 'off';
            rows.push({ name: k.name, how: k.kind_label || k.kind, dir: k.kind === 'knovas_link' ? 'Tür' : 'hinein', kind: k.kind,
                        level: lvl, stateText: k.state_label || k.state, rate: null,
                        last: k.last_run && (k.last_run.finished_at || k.last_run.started_at) || k.last_heartbeat_at, signed: null });
        });
        (c.signed || []).forEach(function (k) {
            var lvl = { live: 'ok', quiet: 'warn', registered: 'warn', pending: 'warn', revoked: 'off' }[k.state] || 'off';
            var calls = (k.calls || []).filter(function (x) { return x && x.at && Date.now() - new Date(x.at).getTime() < 15 * 60000; }).length;
            rows.push({ name: k.name, how: 'signiert', dir: k.flow === 'out' ? 'heraus' : 'hinein', kind: '',
                        level: lvl, stateText: k.state_label || k.state, rate: k.calls ? calls / 15 : null,
                        last: k.last_seen_at, signed: k.state !== 'revoked' && k.state !== 'pending' });
        });
        if (!rows.length) { s.appendChild(c.el('p', 'Noch keine Komponente angemeldet.', 'bb-muted')); return; }
        var t = c.el('table', null, 'bb-table'), hr = c.el('tr');
        ['Komponente', 'Richtung', 'Zustand', 'pro min', 'Zuletzt erfolgreich', 'Signiert', 'Im Brain'].forEach(function (h) { hr.appendChild(c.el('th', h)); });
        var th = c.el('thead'); th.appendChild(hr); t.appendChild(th);
        var tb = c.el('tbody');
        rows.forEach(function (r) {
            var tr = c.el('tr'), name = c.el('td'), st = c.el('td');
            name.appendChild(c.el('strong', r.name)); name.appendChild(c.el('div', r.how, 'bb-tree-sub'));
            if (r.open) { tr.className = 'ix-click'; tr.addEventListener('click', function () { c.go('#builder/indexierung/' + r.open); }); }
            st.appendChild(c.dot(r.level || 'off')); st.appendChild(document.createTextNode(' ' + r.stateText));
            var brain = inBrain(c, r);
            [name, c.el('td', r.dir), st, c.el('td', r.rate === null || r.rate === undefined ? '–' : String(Math.round(r.rate * 10) / 10).replace('.', ',')),
             c.el('td', r.last ? (ago(r.last) || when(r.last)) : '–'),
             c.el('td', r.signed === null ? '–' : r.signed ? 'ja' : 'nein'),
             c.el('td', brain === null ? 'nicht lesbar' : brain ? 'ja' : 'noch nicht', brain === false ? 'ix-warn-text' : '')
            ].forEach(function (td) { tr.appendChild(td); });
            tb.appendChild(tr);
        });
        t.appendChild(tb); s.appendChild(t);
        if (c.signed === null) s.appendChild(c.el('p', 'Signierte Komponenten sind auf dieser Plattform ausgeschaltet.', 'bb-muted'));
    }

    /* ---------------------------------------------------------------- Quellen */
    function profileOrNew() {
        return state.profile || { schedule: 'nightly', throughput: 'normal', paused: false, sources: [] };
    }
    function groupName(c, id) {
        var g = ((c.overview && c.overview.access && c.overview.access.groups) || []).filter(function (x) { return x.id === id; })[0];
        return g ? g.name : id;
    }
    function folderBody(p) {
        return p.sources.map(function (s) { return { path: s.path, recursive: s.recursive, access_groups: s.access_groups || [] }; });
    }
    function drawSources(c) {
        var p = profileOrNew(), cov = state.coverage || {};
        var s = head(c, 'Ordner', 'Was indexiert wird. Wer ein Dokument sieht, bestimmen die Gruppen des Ordners.');
        if (cov.total) {
            var bar = c.el('div', null, 'ix-bar'), fill = c.el('span'); fill.style.width = Math.round((cov.share || 0) * 100) + '%';
            bar.appendChild(fill); s.appendChild(bar);
            s.appendChild(c.el('p', num(cov.synced) + ' von ' + num(cov.total) + ' Dokumenten in Knovas (' + Math.round((cov.share || 0) * 100) + ' %)' +
                (cov.pending + cov.modified ? ', ' + num(cov.pending + cov.modified) + ' warten' : '') + '.', 'bb-small'));
        }
        var ul = c.el('ul', null, 'bb-list ix-folders');
        if (!p.sources.length) ul.appendChild(c.el('li', 'Noch kein Ordner.', 'bb-muted'));
        p.sources.forEach(function (src, i) {
            var li = c.el('li'), who = c.el('div', null, 'ix-grow');
            who.appendChild(c.el('div', src.path, 'ix-path'));
            var g = (src.access_groups || []).map(function (id) { return groupName(c, id); });
            who.appendChild(c.el('div', (src.recursive ? 'mit Unterordnern' : 'nur dieser Ordner') + ' · ' +
                (g.length ? 'sichtbar für ' + g.join(', ') : 'ohne Gruppe: sichtbar nach Standardregel'), 'bb-tree-sub'));
            li.appendChild(who);
            li.appendChild(c.button('Entfernen', 'bb-btn bb-btn-danger', function () {
                var rest = folderBody(p); rest.splice(i, 1);
                act(c, 'Ordner entfernen', ['«' + src.path + '» wird nicht mehr indexiert.',
                    'Seine Dokumente werden beim nächsten Lauf aus Knovas entfernt.'], API + '/profile', { folders: rest });
            }));
            ul.appendChild(li);
        });
        s.appendChild(ul);
        var acts = c.el('div', null, 'bb-acts');
        acts.appendChild(c.button('Ordner hinzufügen', 'bb-btn bb-btn-main', function () { addFolder(c, p); }));
        s.appendChild(acts);

        var t = head(c, 'Tempo und Zeitfenster', 'Wie schnell und wann gelesen wird. Wird sofort übertragen.');
        t.appendChild(segment(c, 'Tempo', state.presets.throughput.map(function (x) {
            return [x.key, x.label + ' (~' + num(x.per_hour) + '/h)']; }), p.throughput, function (v) {
            act(c, 'Tempo ändern', ['Tempo wird «' + label(state.presets.throughput, v) + '».'], API + '/profile', { throughput: v }); }));
        t.appendChild(segment(c, 'Zeitfenster', state.presets.schedule.map(function (x) { return [x.key, x.label]; }), p.schedule, function (v) {
            act(c, 'Zeitfenster ändern', ['Es wird «' + label(state.presets.schedule, v) + '» gelesen.'], API + '/profile', { schedule: v }); }));
        if (state.version) t.appendChild(c.el('p', 'Aktuell Version ' + state.version + '.', 'bb-muted'));
    }
    function label(list, key) { var x = list.filter(function (y) { return y.key === key; })[0]; return x ? x.label : key; }
    function segment(c, title, options, on, pick) {
        var wrap = c.el('div', null, 'ix-seg-row'); wrap.appendChild(c.el('span', title, 'ix-seg-title'));
        var seg = c.el('div', null, 'ix-seg'); seg.setAttribute('role', 'radiogroup'); seg.setAttribute('aria-label', title);
        options.forEach(function (o) {
            var b = c.button(o[1], 'ix-seg-btn', function () { if (o[0] !== on) pick(o[0]); });
            b.setAttribute('role', 'radio'); b.setAttribute('aria-checked', o[0] === on ? 'true' : 'false');
            seg.appendChild(b);
        });
        wrap.appendChild(seg);
        return wrap;
    }
    // Adding a folder: browse the connector's folders one level at a time, choose the groups, then save.
    function addFolder(c, p) {
        var k = c.card('Ordner hinzufügen'), chosen = null, root = null;
        var list = c.el('div', null, 'bb-pick'), path = c.el('p', null, 'ix-path'), up = c.button('↑ Eine Ebene höher', 'bb-link', function () {
            if (!root) return; open(root.replace(/\/[^\/]*$/, '') || null); });
        k.content.appendChild(up); k.content.appendChild(list);
        k.content.appendChild(c.el('p', 'Gewählt:', 'bb-small')); k.content.appendChild(path);
        var rec = c.el('label', null, 'bb-pick-row'), box = c.el('input'); box.type = 'checkbox'; box.checked = true;
        rec.appendChild(box); rec.appendChild(document.createTextNode('mit Unterordnern')); k.content.appendChild(rec);
        var groups = (c.overview && c.overview.access && c.overview.access.groups) || [], picks = {};
        if (groups.length) {
            k.content.appendChild(c.el('p', 'Sichtbar für (Gruppen aus Datenzugriff):', 'bb-small'));
            var gl = c.el('div', null, 'bb-pick');
            groups.forEach(function (g) {
                var r = c.el('label', null, 'bb-pick-row'), i = c.el('input'); i.type = 'checkbox';
                i.addEventListener('change', function () { picks[g.id] = i.checked; });
                r.appendChild(i); r.appendChild(document.createTextNode(g.name)); gl.appendChild(r);
            });
            k.content.appendChild(gl);
        }
        function open(at) {
            list.textContent = ''; list.appendChild(c.el('p', 'Wird gelesen …', 'bb-muted'));
            c.get(API + '/folders' + (at ? '?root=' + encodeURIComponent(at) : '')).then(function (r) {
                list.textContent = '';
                if (r.status !== 200) { list.appendChild(c.el('p', r.data.error || 'Nicht lesbar.', 'bb-error')); return; }
                root = r.data.root || at; chosen = chosen || root; path.textContent = chosen || '–';
                if (!r.data.folders.length) list.appendChild(c.el('p', 'Keine Unterordner.', 'bb-muted'));
                r.data.folders.forEach(function (f) {
                    var row = c.el('div', null, 'bb-pick-row ix-folder-row');
                    var pick = c.button(f.name, 'bb-link', function () { chosen = f.path; path.textContent = f.path; });
                    row.appendChild(pick); row.appendChild(c.button('öffnen ›', 'bb-link ix-open', function () { chosen = f.path; open(f.path); }));
                    list.appendChild(row);
                });
            });
        }
        open(null);
        k.bar.appendChild(c.button('Abbrechen', 'bb-btn', c.closeCard));
        k.bar.appendChild(c.button('Hinzufügen', 'bb-btn bb-btn-main', function () {
            if (!chosen) { k.fail('Zuerst einen Ordner wählen.'); return; }
            if (p.sources.some(function (s) { return s.path === chosen; })) { k.fail('Dieser Ordner ist schon dabei.'); return; }
            var ids = Object.keys(picks).filter(function (id) { return picks[id]; });
            var all = folderBody(p).concat([{ path: chosen, recursive: box.checked, access_groups: ids }]);
            act(c, 'Ordner hinzufügen', ['«' + chosen + '» wird indexiert' + (box.checked ? ', mit Unterordnern' : '') + '.',
                ids.length ? 'Sichtbar für: ' + ids.map(function (id) { return groupName(c, id); }).join(', ') + '.'
                           : 'Ohne Gruppe: sichtbar nach der Standardregel aus Datenzugriff.'], API + '/profile', { folders: all });
        }));
    }

    /* ---------------------------------------------------------------- Lauf */
    function drawRun(c) {
        var run = state.run || {}, s = head(c, 'Lauf');
        if (flashText) { s.appendChild(c.el('p', flashText, 'ix-flash')); flashText = ''; }
        if (!state.connector || !state.run) { s.appendChild(c.el('p', (state.verdict || {}).text || 'Nicht erreichbar.', 'bb-error')); return; }
        var top = c.el('div', null, 'ix-run'), st = c.el('div', null, 'ix-run-state');
        st.appendChild(c.dot((state.verdict || {}).level || 'off'));
        st.appendChild(c.el('strong', ' ' + run.label));
        if (run.last_run_at) st.appendChild(c.el('span', ' · letzter Durchgang ' + when(run.last_run_at), 'bb-muted'));
        top.appendChild(st);
        var acts = c.el('div', null, 'bb-acts');
        var running = run.state === 'running' || run.state === 'idle' || run.state === 'paused_outside_window' || run.state === 'rate_limited';
        acts.appendChild(c.button('Starten', 'bb-btn' + (running ? '' : ' bb-btn-main'), function () {
            act(c, 'Indexierung starten', ['Der Knovas Connector beginnt mit dem aktuellen Profil.'], API + '/start'); }));
        acts.appendChild(c.button('Anhalten', 'bb-btn bb-btn-danger', function () {
            act(c, 'Indexierung anhalten', ['Der Knovas Connector hört nach dem laufenden Dokument auf.', 'Nichts wird gelöscht.'], API + '/stop'); }));
        top.appendChild(acts);
        s.appendChild(top);
        if (run.last_error) s.appendChild(c.el('p', 'Letzter Fehler: ' + run.last_error, 'bb-error'));
        if (run.total) {
            var bar = c.el('div', null, 'ix-bar'), fill = c.el('span'); fill.style.width = Math.round(run.done / run.total * 100) + '%';
            bar.appendChild(fill); s.appendChild(bar);
            s.appendChild(c.el('p', num(run.done) + ' von ' + num(run.total) + ' · ' + num(run.waiting) + ' warten' +
                (run.minutes_left ? ' · noch etwa ' + duration(run.minutes_left * 60) : ''), 'bb-small'));
        } else s.appendChild(c.el('p', 'Noch kein vollständiger Durchgang gezählt.', 'bb-muted'));
        var steps = head(c, 'Schritte', 'Jedes Dokument: lesen, Text erkennen, senden, bei Knovas speichern.');
        var row = c.el('div', null, 'ix-steps'), tp = state.throughput || {}, today = tp.today || {};
        var reasons = {}; (state.reasons || []).forEach(function (r) { reasons[r.key] = r.count; });
        [['Lesen', num(state.coverage && state.coverage.total) + ' gefunden', null],
         ['Text erkennen', reasons.partial || reasons.retrying ? num((reasons.partial || 0) + (reasons.retrying || 0)) + ' mit Problemen' : 'ohne Probleme',
          reasons.partial || reasons.retrying ? 'warn' : null],
         ['Senden', num(today.sent) + ' heute', today.failed ? 'warn' : null],
         ['Bei Knovas angenommen', tp.last_success_at ? 'zuletzt ' + ago(tp.last_success_at) : '–', null]
        ].forEach(function (x, i) {
            if (i) row.appendChild(c.el('span', '→', 'bb-arrow'));
            var b = c.el('div', null, 'ix-step' + (x[2] ? ' ix-' + x[2] : ''));
            b.appendChild(c.el('strong', x[0])); b.appendChild(c.el('div', x[1], 'bb-tree-sub'));
            row.appendChild(b);
        });
        steps.appendChild(row);
    }

    /* ---------------------------------------------------------------- Tempo */
    function drawTempo(c) {
        var tp = state.throughput, s = head(c, 'Tempo', 'Dokumente, die Knovas angenommen hat. Die letzten sechs Stunden.');
        if (!tp || !tp.buckets) { s.appendChild(c.el('p', 'Dieser Knovas Connector meldet sein Tempo noch nicht (Update nötig).', 'bb-muted')); return; }
        var tiles = c.el('div', null, 'ix-tiles'), limit = tp.limit_per_minute;
        tile(c, tiles, 'Dokumente pro Minute', String(tp.per_minute).replace('.', ','), limit ? 'Grenze ' + limit + '/min' : 'letzte 15 min');
        var d = tp.change_to_accepted_seconds || {};
        tile(c, tiles, 'Änderung bis angenommen', duration(d.p50) || '–', d.count ? 'Median, ' + d.count + ' Änderungen letzte Stunde' : 'keine neuen Änderungen');
        tile(c, tiles, 'Heute gesendet', num((tp.today || {}).sent), (tp.today || {}).failed ? num(tp.today.failed) + ' fehlgeschlagen' : 'ohne Fehler',
             (tp.today || {}).failed ? 'warn' : null);
        s.appendChild(tiles);
        s.appendChild(chart(c, tp.buckets, tp.bucket_minutes || 5, limit));
        s.appendChild(c.el('p', 'Gezählt seit ' + when(tp.since) + ' (Neustart des Connectors).', 'bb-muted'));
    }
    function chart(c, buckets, minutes, limit) {
        var W = 720, H = 180, P = 28, ns = 'http://www.w3.org/2000/svg';
        var perMin = buckets.map(function (b) { return b.sent / minutes; });
        var max = Math.max.apply(null, perMin.concat([limit || 0, 1])) * 1.15;
        var svg = document.createElementNS(ns, 'svg'); svg.setAttribute('viewBox', '0 0 ' + W + ' ' + H); svg.setAttribute('class', 'ix-chart');
        svg.setAttribute('role', 'img'); svg.setAttribute('aria-label', 'Dokumente pro Minute, letzte sechs Stunden');
        function x(i) { return P + i * (W - P - 6) / Math.max(1, buckets.length - 1); }
        function y(v) { return H - 20 - v / max * (H - 30); }
        function line(x1, y1, x2, y2, cls) { var l = document.createElementNS(ns, 'line'); l.setAttribute('x1', x1); l.setAttribute('y1', y1);
            l.setAttribute('x2', x2); l.setAttribute('y2', y2); l.setAttribute('class', cls); svg.appendChild(l); }
        function text(tx, ty, s, cls) { var t = document.createElementNS(ns, 'text'); t.setAttribute('x', tx); t.setAttribute('y', ty);
            t.setAttribute('class', cls || 'ix-axis'); t.textContent = s; svg.appendChild(t); }
        line(P, H - 20, W - 6, H - 20, 'ix-base');
        if (limit) { line(P, y(limit), W - 6, y(limit), 'ix-limit'); text(W - 6, y(limit) - 4, 'Grenze ' + limit + '/min', 'ix-axis ix-end'); }
        var area = 'M' + x(0) + ' ' + y(0);
        perMin.forEach(function (v, i) { area += ' L' + x(i) + ' ' + y(v); });
        area += ' L' + x(perMin.length - 1) + ' ' + y(0) + ' Z';
        var pa = document.createElementNS(ns, 'path'); pa.setAttribute('d', area); pa.setAttribute('class', 'ix-area'); svg.appendChild(pa);
        var d = ''; perMin.forEach(function (v, i) { d += (i ? ' L' : 'M') + x(i) + ' ' + y(v); });
        var pl = document.createElementNS(ns, 'path'); pl.setAttribute('d', d); pl.setAttribute('class', 'ix-line'); svg.appendChild(pl);
        buckets.forEach(function (b, i) { if (b.failed) { var r = document.createElementNS(ns, 'circle'); r.setAttribute('cx', x(i)); r.setAttribute('cy', H - 20);
            r.setAttribute('r', 3); r.setAttribute('class', 'ix-fail'); var tt = document.createElementNS(ns, 'title'); tt.textContent = b.failed + ' fehlgeschlagen';
            r.appendChild(tt); svg.appendChild(r); } });
        for (var i = 0; i < buckets.length; i += 12) text(x(i), H - 4, new Date(buckets[i].start).toLocaleTimeString('de-CH', { hour: '2-digit', minute: '2-digit' }));
        text(2, y(max / 1.15) + 4, String(Math.round(max / 1.15)));
        return svg;
    }

    /* ---------------------------------------------------------------- Zustand */
    function drawHealth(c) {
        var v = state.verdict || {}, s = head(c, 'Zustand');
        var box = c.el('div', null, 'ix-verdict ix-' + (v.level || 'off'));
        box.appendChild(c.dot(v.level || 'off')); box.appendChild(c.el('strong', ' ' + (v.text || '–')));
        s.appendChild(box);
        var ul = c.el('ul', null, 'bb-list');
        (state.checks || []).forEach(function (k) {
            var li = c.el('li'); li.appendChild(c.dot(k.ok ? 'ok' : 'bad'));
            li.appendChild(c.el('span', k.name, 'ix-grow')); li.appendChild(c.el('span', /^\d{4}-/.test(k.text) ? when(k.text) : k.text, 'bb-muted'));
            ul.appendChild(li);
        });
        s.appendChild(ul);
        var r = head(c, 'Nicht in Knovas', 'Warum Dokumente fehlen, mit dem, was zu tun ist.');
        if (!state.reasons_reported) r.appendChild(c.el('p', 'Dieser Knovas Connector meldet die Gründe noch nicht (Update nötig).', 'bb-muted'));
        else if (!(state.reasons || []).length) r.appendChild(c.el('p', 'Keine. Alles Gefundene ist in Knovas.', 'bb-muted'));
        else {
            var t = c.el('table', null, 'bb-table'), tb = c.el('tbody');
            state.reasons.forEach(function (x) {
                var tr = c.el('tr'); tr.appendChild(c.el('td', x.label)); tr.appendChild(c.el('td', num(x.count), 'ix-num'));
                tr.appendChild(c.el('td', x.action, 'bb-muted')); tb.appendChild(tr);
            });
            t.appendChild(tb); r.appendChild(t);
        }
        var h = head(c, 'Für den Support', 'Profil ohne Pfade und Gruppennamen, Zustand und Zahlen. Keine Dokumentnamen.');
        var acts = c.el('div', null, 'bb-acts');
        var note = c.el('span', '', 'bb-muted');
        acts.appendChild(c.button('Support-Paket kopieren', 'bb-btn', function () {
            fetch(API + '/support', { credentials: 'same-origin' }).then(function (x) { return x.text(); }).then(function (txt) {
                return navigator.clipboard.writeText(txt).then(function () { note.textContent = ' Kopiert.'; });
            }).catch(function () { note.textContent = ' Nicht kopiert.'; });
        }));
        acts.appendChild(note);
        h.appendChild(acts);
    }

    /* ---------------------------------------------------------------- Datei finden */
    var FIELD = { synced: 'in Knovas', partial: 'in Knovas, Text unvollständig', waiting: 'wartet auf erneuten Versuch', skipped: 'nicht lesbar, übersprungen' };
    function fileState(d) {
        if (d.transmission_key_id && /^skip:/.test(d.transmission_key_id)) return ['skipped', 'bad'];
        if (!d.last_uploaded_at && !d.transmission_key_id) return ['waiting', 'warn'];
        if (d.partial) return ['partial', 'warn'];
        return ['synced', 'ok'];
    }
    function drawFind(c) {
        var s = head(c, 'Datei finden', 'Ist eine Datei in Knovas? Ein Teil des Namens oder Pfads genügt.');
        var form = c.el('form', null, 'ix-find'), q = c.el('input'); q.type = 'search'; q.value = lastQuery; q.placeholder = 'z. B. Vertrag_2024';
        q.setAttribute('aria-label', 'Datei suchen');
        form.appendChild(q); var go = c.el('button', 'Suchen', 'bb-btn bb-btn-main'); go.type = 'submit'; form.appendChild(go);
        s.appendChild(form);
        var out = c.el('div'); s.appendChild(out);
        form.addEventListener('submit', function (ev) {
            ev.preventDefault(); lastQuery = q.value.trim();
            out.textContent = ''; out.appendChild(c.el('p', 'Wird gesucht …', 'bb-muted'));
            c.get(API + '/document?q=' + encodeURIComponent(lastQuery)).then(function (r) { found = r; show(); });
        });
        function show() {
            out.textContent = '';
            if (!found) return;
            if (found.status !== 200) { out.appendChild(c.el('p', found.data.error || 'Nicht gefunden.', 'bb-error')); return; }
            var docs = found.data.documents || [];
            if (!docs.length) { out.appendChild(c.el('p', 'Keine Datei mit «' + lastQuery + '» bekannt. Liegt sie in einem Ordner unter «Quellen»?', 'bb-muted')); return; }
            var ul = c.el('ul', null, 'bb-list');
            docs.forEach(function (d) {
                var st = fileState(d), li = c.el('li'), who = c.el('div', null, 'ix-grow');
                li.appendChild(c.dot(st[1]));
                who.appendChild(c.el('div', d.path, 'ix-path'));
                var bits = [FIELD[st[0]]];
                if (d.last_uploaded_at) bits.push('gesendet ' + when(d.last_uploaded_at));
                if (d.mtime_iso) bits.push('geändert ' + when(d.mtime_iso));
                if (d.retry_count) bits.push(d.retry_count + ' Versuche');
                if (d.fields_outcome && d.fields_outcome !== 'none') bits.push('Felder: ' + d.fields_outcome);
                who.appendChild(c.el('div', bits.join(' · '), 'bb-tree-sub'));
                li.appendChild(who); ul.appendChild(li);
            });
            out.appendChild(ul);
            if (found.data.limited) out.appendChild(c.el('p', 'Die ersten 20 Treffer. Genauer suchen für weitere.', 'bb-muted'));
        }
        show();
        q.focus();
    }

    /* ---------------------------------------------------------------- Verlauf */
    var ACTION = { 'ingestion.profile_pushed': 'Profil übertragen', 'ingestion.started': 'Gestartet', 'ingestion.stopped': 'Angehalten' };
    function drawLog(c) {
        var s = head(c, 'Versionen', 'Jede Änderung an Ordnern, Tempo oder Zeitfenster ist eine Version.');
        var t = c.el('table', null, 'bb-table'), hr = c.el('tr');
        ['Version', 'Wann', 'Wer', 'Ordner', 'Tempo', 'Zeitfenster', ''].forEach(function (h) { hr.appendChild(c.el('th', h)); });
        var th = c.el('thead'); th.appendChild(hr); t.appendChild(th);
        var tb = c.el('tbody');
        (state.versions || []).forEach(function (v) {
            var tr = c.el('tr'), last = c.el('td');
            if (v.current) last.appendChild(c.el('span', 'aktuell', 'bb-tag'));
            else last.appendChild(c.button('Wiederherstellen', 'bb-link', function () {
                act(c, 'Version ' + v.version + ' wiederherstellen', ['Ordner, Tempo und Zeitfenster wie in Version ' + v.version + '.',
                    'Dokumentfelder bleiben, wie sie jetzt sind.'], API + '/restore/' + v.version);
            }));
            [c.el('td', String(v.version)), c.el('td', when(v.created_at)), c.el('td', v.by || '–'), c.el('td', String(v.folders)),
             c.el('td', label(state.presets.throughput, v.throughput)), c.el('td', label(state.presets.schedule, v.schedule)), last
            ].forEach(function (td) { tr.appendChild(td); });
            tb.appendChild(tr);
        });
        if (!(state.versions || []).length) { var tr = c.el('tr'), td = c.el('td', 'Noch keine Version.', 'bb-muted'); td.colSpan = 7; tr.appendChild(td); tb.appendChild(tr); }
        t.appendChild(tb); s.appendChild(t);
        var l = head(c, 'Protokoll', 'Wer was gestartet, angehalten oder übertragen hat.');
        if (!logRows) { l.appendChild(c.el('p', 'Wird gelesen …', 'bb-muted'));
            c.get(API + '/log').then(function (r) { logRows = r.status === 200 ? r.data.entries : []; draw(c); }); return; }
        if (!logRows.length) { l.appendChild(c.el('p', 'Noch nichts.', 'bb-muted')); return; }
        var ul = c.el('ul', null, 'bb-list');
        logRows.forEach(function (e) {
            var li = c.el('li');
            li.appendChild(c.el('span', when(e.at), 'ix-when'));
            li.appendChild(c.el('span', ACTION[e.action] || e.action, 'ix-grow'));
            li.appendChild(c.el('span', e.who || '–', 'bb-muted'));
            ul.appendChild(li);
        });
        l.appendChild(ul);
    }

    window.KnovasIndexing = { draw: draw, guide: 'Was soll indexiert werden, und wie schnell?' };
})();
