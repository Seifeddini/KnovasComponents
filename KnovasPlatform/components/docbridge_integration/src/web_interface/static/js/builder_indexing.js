/* «Indexierung» in the Builder (SS-1718, Siran 20 Dec 2026): manage document indexing and see its speed and health.
 *
 * shell.js draws the step and hands this file its helpers (window.KnovasIndexing.draw(ctx)). One component at a time
 * (Siran, 20 Dec 2026: the components are on the Link map; a click there opens their windows here), chosen in the row
 * on top; the Knovas Connector has six windows, one thing each: «Quellen» (folders, tempo, time windows), «Lauf»
 * (start, stop, progress), «Tempo» (documents per minute over six hours), «Zustand» (verdict, checks, why documents
 * are missing, support bundle), «Datei finden», «Verlauf». A signed component (BB-01) and an enrolled one (Link,
 * Jira, sync) get the windows their numbers fill. Route: #builder/indexierung/<window>[/<sig-id|reg-id>].
 * Reads GET /builder/api/indexing/state; writes go to the same API at once (no second person, Siran 20 Dec 2026),
 * each after a card that says what happens.
 */
(function () {
    'use strict';
    var API = '/builder/api/indexing';
    var LABEL = { quellen: 'Quellen', lauf: 'Lauf', tempo: 'Tempo', zustand: 'Zustand', datei: 'Datei finden', verlauf: 'Verlauf' };
    var WINDOWS = { connector: ['quellen', 'lauf', 'tempo', 'zustand', 'datei', 'verlauf'],
                    signed: ['quellen', 'lauf', 'tempo', 'zustand', 'verlauf'], registry: ['quellen', 'zustand', 'verlauf'] };
    var state = null, loading = null, sub = 'lauf', who = '', lastQuery = '', found = null, logRows = null;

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

    // Every component that moves data, as the Link map shows it: the connector, the enrolled ones, the signed ones.
    function components(ctx) {
        var out = [];
        if (state && state.connector) out.push({ key: 'connector', name: 'Knovas Connector', kind: 'connector', level: (state.verdict || {}).level || 'off' });
        ((ctx.overview && ctx.overview.components) || []).forEach(function (k) {
            out.push({ key: 'reg-' + k.id, name: k.name, kind: 'registry', row: k,
                       level: { online: 'ok', degraded: 'warn', offline: 'bad', paused: 'off', pending: 'warn', revoked: 'off' }[k.state] || 'off' });
        });
        (ctx.signed || []).forEach(function (k) {
            out.push({ key: 'sig-' + k.id, name: k.name, kind: 'signed', row: k,
                       level: { live: 'ok', quiet: 'warn', registered: 'warn', pending: 'warn', revoked: 'off' }[k.state] || 'off' });
        });
        return out;
    }
    function hashOf(tab, key) { return '#builder/indexierung/' + tab + (key && key !== 'connector' ? '/' + key : ''); }

    function draw(ctx) {
        var el = ctx.el, body = ctx.body;
        body.textContent = '';
        if (!state) { body.appendChild(el('p', 'Wird gelesen …', 'bb-muted')); load(ctx).then(function () { draw(ctx); }); return; }
        if (state.error) { body.appendChild(el('p', state.error, 'bb-error')); return; }
        var all = components(ctx);
        who = ctx.who || who || (all[0] && all[0].key) || '';
        var me = all.filter(function (x) { return x.key === who; })[0] || all[0];
        if (!me) { body.appendChild(el('p', 'Noch keine Komponente angemeldet. Neue kommen über die Link-Karte dazu.', 'bb-muted')); return; }
        who = me.key;
        var tabs = WINDOWS[me.kind];
        sub = ctx.sub && tabs.indexOf(ctx.sub) >= 0 ? ctx.sub : tabs.indexOf(sub) >= 0 ? sub : tabs[0];
        // Which component: one chip each, the map one click away.
        var pick = el('nav', null, 'ix-who'); pick.setAttribute('aria-label', 'Komponente');
        all.forEach(function (x) {
            var b = ctx.button('', 'ix-who-chip', function () { ctx.go(hashOf(WINDOWS[x.kind].indexOf(sub) >= 0 ? sub : WINDOWS[x.kind][0], x.key)); });
            b.appendChild(ctx.dot(x.level)); b.appendChild(document.createTextNode(' ' + x.name));
            b.setAttribute('aria-current', x.key === who ? 'true' : 'false');
            pick.appendChild(b);
        });
        pick.appendChild(ctx.button('Auf der Link-Karte', 'bb-link ix-who-map', function () { ctx.go('#link'); }));
        body.appendChild(pick);
        var nav = el('nav', null, 'ix-tabs'); nav.setAttribute('role', 'tablist');
        tabs.forEach(function (t) {
            var b = ctx.button(LABEL[t], 'ix-tab', function () { ctx.go(hashOf(t, who)); });
            b.setAttribute('role', 'tab'); b.setAttribute('aria-selected', t === sub ? 'true' : 'false');
            nav.appendChild(b);
        });
        body.appendChild(nav);
        var pane = el('div', null, 'ix-pane'); body.appendChild(pane);
        var c = Object.create(ctx); c.pane = pane; c.me = me;
        if (me.kind === 'connector')
            ({ quellen: drawSources, lauf: drawRun, tempo: drawTempo, zustand: drawHealth, datei: drawFind, verlauf: drawLog })[sub](c);
        else if (me.kind === 'signed')
            ({ quellen: signedSources, lauf: signedRun, tempo: signedTempo, zustand: partHealth, verlauf: signedLog })[sub](c);
        else ({ quellen: regSources, zustand: partHealth, verlauf: regLog })[sub](c);
        var foot = el('p', null, 'bb-foot');
        foot.appendChild(el('span', me.kind === 'connector' ? 'Live vom Knovas Connector. ' : 'Aus dem Register der Plattform. '));
        foot.appendChild(ctx.button('Neu lesen', 'bb-link', function () { state = null; logRows = null; brainNames = null; draw(ctx); }));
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
                if (c.ok(r)) { c.closeCard(); state = null; logRows = null; brainNames = null; flash(c, r.data.text); load(c, true).then(function () { draw(c); }); return; }
                yes.disabled = false; k.fail(r.data.error || ('Nicht ausgeführt (' + r.status + ').'));
            });
        });
        k.bar.appendChild(yes);
    }
    var flashText = '';
    function flash(c, text) { flashText = text || ''; }

    /* ---------------------------------------------------------------- Alle Komponenten */
    // «Im Brain»: a Service the Platform wrote (GET /brain), or a component the Link map draws from the Brain.
    var brainNames = null;
    function loadBrain(c) {
        if (brainNames !== null) return;
        brainNames = 'loading';
        c.get(API + '/brain').then(function (r) {
            brainNames = r.status === 200 && r.data.brain ? (r.data.names || []).map(function (n) { return String(n).toLowerCase(); }) : [];
            if (sub === 'zustand') draw(c);
        });
    }
    function inBrain(c, comp) {
        var name = String(comp.name || '').toLowerCase();
        if (Array.isArray(brainNames) && brainNames.indexOf(name) >= 0) return true;
        var sites = (c.linkMap && c.linkMap.sites) || [];
        if (!c.linkMap || !c.linkMap.brain) return Array.isArray(brainNames) && brainNames.length ? false : null;
        return sites.some(function (s) {
            return (s.behind || []).concat(s.link ? [s.link] : []).some(function (b) {
                return (comp.kind && b.kind === comp.kind) || String(b.name || '').toLowerCase() === name;
            });
        });
    }
    // «Im Brain» and the write, for every component (builder/component_brain.py).
    function brainSection(c) {
        loadBrain(c);
        var s = head(c, 'Im Brain', 'Jede Komponente ist ein Service im Brain, jede Quelle und jedes Ziel ein Datenfluss.');
        var known = inBrain(c, c.me.kind === 'registry' ? c.me.row : { name: c.me.name, kind: c.me.kind === 'connector' ? 'knovas_connector' : '' });
        s.appendChild(c.el('p', known === null ? 'Das Brain ist nicht lesbar.' : known ? 'Im Brain beschrieben.' : 'Noch nicht im Brain.',
                           known === false ? 'ix-warn-text' : 'bb-small'));
        var bar = c.el('div', null, 'bb-acts');
        bar.appendChild(c.button('Ins Brain schreiben', 'bb-btn', function () {
            act(c, 'Komponenten ins Brain schreiben', [
                'Jede signierte Komponente und der Knovas Connector werden ein Service im Brain.',
                'Jede Quelle und jedes Ziel wird ein Datenfluss, mit Zustand, zuletzt gesehen und Zahlen.',
                'Ein zweites Mal schreibt nur, was sich geändert hat.'], API + '/brain');
        }));
        s.appendChild(bar);
    }
    function partHealth(c) {
        var r = c.me.row, s = head(c, 'Zustand');
        if (flashText) { s.appendChild(c.el('p', flashText, 'ix-flash')); flashText = ''; }
        var tiles = c.el('div', null, 'ix-tiles');
        if (c.me.kind === 'signed') {
            var share = r.requests ? r.errors / r.requests : 0;
            tile(c, tiles, 'Zustand', r.state_label || r.state, null, c.me.level === 'ok' ? null : 'warn');
            tile(c, tiles, 'Signiert', r.state === 'pending' ? 'wartet auf Schlüssel' : r.state === 'revoked' ? 'widerrufen' : 'ja', r.signature);
            tile(c, tiles, 'Fehler', num(r.errors), r.requests ? String(Math.round(share * 1000) / 10).replace('.', ',') + ' % der Aufrufe' : null, share > 0.05 ? 'warn' : null);
            tile(c, tiles, 'Zuletzt gesehen', r.last_seen_at ? ago(r.last_seen_at) || when(r.last_seen_at) : 'noch nie');
        } else {
            tile(c, tiles, 'Zustand', r.state_label || r.state, null, c.me.level === 'ok' ? null : 'warn');
            tile(c, tiles, 'Zuletzt gemeldet', r.last_heartbeat_at ? ago(r.last_heartbeat_at) || when(r.last_heartbeat_at) : 'noch nie');
            tile(c, tiles, 'Offene Fehler', num(r.open_errors || 0), null, r.open_errors ? 'warn' : null);
            tile(c, tiles, 'Version', r.version || '–', r.schedule_text || null);
        }
        s.appendChild(tiles);
        if (c.me.kind === 'signed' && c.signedCard) {
            var bar = c.el('div', null, 'bb-acts');
            bar.appendChild(c.button('Schlüssel verwalten', 'bb-btn', function () { c.signedCard(r.id); }));
            s.appendChild(bar);
        }
        brainSection(c);
    }
    function signedSources(c) {
        var r = c.me.row, s = head(c, 'Quellen und Ziele', 'Was die Komponente bei jedem signierten Aufruf als Quelle und Ziel angibt.');
        if (r.purpose) s.appendChild(c.el('p', r.purpose, 'bb-small'));
        if (!(r.hops || []).length) { s.appendChild(c.el('p', 'Noch kein Aufruf gemeldet.', 'bb-muted')); return; }
        s.appendChild(table(c, ['Richtung', 'Quelle oder Ziel', 'Aufrufe', 'Volumen', 'Zuletzt'], r.hops.map(function (h) {
            return [h.direction === 'in' ? 'liest aus' : 'schreibt nach', h.peer, num(h.requests), size(h.bytes), h.last_seen_at ? ago(h.last_seen_at) || when(h.last_seen_at) : '–'];
        })));
    }
    function signedRun(c) {
        var r = c.me.row, s = head(c, 'Lauf'), tiles = c.el('div', null, 'ix-tiles');
        tile(c, tiles, 'Aufrufe', num(r.requests), 'seit ' + (r.first_seen_at ? when(r.first_seen_at) : '–'));
        tile(c, tiles, 'Volumen', size(r.bytes));
        tile(c, tiles, 'Zuletzt', r.last_seen_at ? ago(r.last_seen_at) || when(r.last_seen_at) : 'noch nie');
        tile(c, tiles, 'Art', (r.layer === 'frontend' ? 'Frontend' : 'Backend') + ', ' + (r.flow === 'out' ? 'liest aus dem Brain' : 'bringt ins Brain'));
        s.appendChild(tiles);
        s.appendChild(c.el('p', 'Gestartet und angehalten wird sie dort, wo ihr Code läuft.', 'bb-muted'));
    }
    function signedTempo(c) {
        var r = c.me.row, s = head(c, 'Tempo', 'Aus den letzten ' + (r.calls || []).length + ' gemeldeten Aufrufen.');
        var calls = r.calls || [], recent = calls.filter(function (x) { return Date.now() - new Date(x.at).getTime() < 15 * 60000; });
        var tiles = c.el('div', null, 'ix-tiles');
        tile(c, tiles, 'pro Minute', String(Math.round(recent.length / 15 * 10) / 10).replace('.', ','), 'letzte 15 Minuten');
        var ms = calls.map(function (x) { return x.duration_ms; }).sort(function (a, b) { return a - b; });
        tile(c, tiles, 'Dauer (Median)', ms.length ? ms[Math.floor(ms.length / 2)] + ' ms' : '–');
        tile(c, tiles, 'Pro Aufruf', calls.length ? size(calls.reduce(function (a, x) { return a + x.bytes; }, 0) / calls.length) : '–');
        s.appendChild(tiles);
        s.appendChild(c.el('p', 'Für Prometheus: /metrics/components (knovas_component_*).', 'bb-muted bb-small'));
    }
    function signedLog(c) {
        var r = c.me.row, s = head(c, 'Verlauf', 'Die letzten gemeldeten Aufrufe, neueste zuerst.');
        if (!(r.calls || []).length) { s.appendChild(c.el('p', 'Noch kein Aufruf.', 'bb-muted')); return; }
        s.appendChild(table(c, ['Wann', 'Weg', 'Volumen', 'Dauer', ''], r.calls.map(function (x) {
            return [when(x.at), [x.source, r.name, x.target].filter(Boolean).join(' → '), size(x.bytes), x.duration_ms + ' ms', x.ok ? 'ok' : 'fehlgeschlagen'];
        })));
    }
    // An enrolled component (Link, Jira, sync): its data flows as the Brain describes them (the Link map's sites).
    function siteOf(c, row) {
        var sites = (c.linkMap && c.linkMap.sites) || [];
        for (var i = 0; i < sites.length; i++) {
            var site = sites[i];
            if (row.kind === 'knovas_link' && (row.site === site.site || String(row.name).indexOf(site.site) >= 0)) return { site: site };
            var b = (site.behind || []).filter(function (x) { return x.kind === row.kind; })[0];
            if (b && (row.site === site.site || String(row.name).indexOf(site.site) >= 0)) return { site: site, behind: b };
        }
        return null;
    }
    var FLOW = { live: 'aktiv', planned: 'geplant', retired: 'stillgelegt', unknown: 'Status offen' };
    function regSources(c) {
        var r = c.me.row, s = head(c, 'Quellen und Ziele', 'Wie das Brain die Datenflüsse dieser Komponente beschreibt.');
        var at = siteOf(c, r), rows = [];
        if (at && at.behind) {
            at.behind.reads.forEach(function (f) { rows.push(['liest aus', f.peer, FLOW[f.status] || f.status, f.notes || '']); });
            at.behind.to_link.forEach(function (f) { rows.push(['sendet an', f.peer, FLOW[f.status] || f.status, f.notes || '']); });
        } else if (at) {
            (at.site.behind || []).forEach(function (b) { rows.push(['dahinter', b.name, '', '']); });
            (at.site.sends || []).forEach(function (f) { rows.push(['sendet an', f.peer, FLOW[f.status] || f.status, f.notes || '']); });
        }
        if (rows.length) s.appendChild(table(c, ['Richtung', 'Quelle oder Ziel', 'Status', 'Notiz'], rows));
        else s.appendChild(c.el('p', at ? 'Keine Datenflüsse im Brain.' : 'Diese Komponente ist im Brain noch nicht beschrieben.', 'bb-muted'));
    }
    function regLog(c) {
        var r = c.me.row, run = r.last_run, s = head(c, 'Verlauf', 'Der letzte Lauf, wie die Komponente ihn gemeldet hat.');
        if (!run) { s.appendChild(c.el('p', 'Noch kein Lauf gemeldet.', 'bb-muted')); return; }
        var tiles = c.el('div', null, 'ix-tiles');
        tile(c, tiles, 'Begonnen', when(run.started_at));
        tile(c, tiles, 'Beendet', run.finished_at ? when(run.finished_at) : 'läuft');
        tile(c, tiles, 'Ergebnis', run.outcome || run.status || '–', null, (run.outcome || run.status) && /fail|error/.test(run.outcome || run.status) ? 'warn' : null);
        s.appendChild(tiles);
    }
    function table(c, heads, rows) {
        var t = c.el('table', null, 'bb-table'), hr = c.el('tr');
        heads.forEach(function (h) { hr.appendChild(c.el('th', h)); });
        var th = c.el('thead'); th.appendChild(hr); t.appendChild(th);
        var tb = c.el('tbody');
        rows.forEach(function (r) { var tr = c.el('tr'); r.forEach(function (v) { tr.appendChild(c.el('td', String(v))); }); tb.appendChild(tr); });
        t.appendChild(tb);
        return t;
    }
    function size(b) {
        b = Number(b) || 0;
        return b < 1024 ? Math.round(b) + ' B' : b < 1048576 ? Math.round(b / 1024) + ' KB' : (b / 1048576).toFixed(1).replace('.', ',') + ' MB';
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
        var s = head(c, 'Ordner', 'Was indexiert wird.');
        var who0 = c.el('p', null, 'bb-small');
        who0.appendChild(document.createTextNode('Wer ein Dokument sieht, regeln die Ordner in '));
        who0.appendChild(c.button('Datenzugriff', 'bb-link', function () { c.go('#builder/zugriff'); }));
        who0.appendChild(document.createTextNode('. Hier wird das nicht noch einmal eingestellt.'));
        s.appendChild(who0);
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
            var per = (cov.sources || []).filter(function (x) { return x.index === i; })[0];
            if (per && per.total) {
                var pb = c.el('div', null, 'ix-bar ix-bar-small'), pf = c.el('span'); pf.style.width = Math.round(per.synced / per.total * 100) + '%';
                pb.appendChild(pf); who.appendChild(pb);
                who.appendChild(c.el('div', num(per.synced) + ' von ' + num(per.total) + ' in Knovas' + (per.waiting ? ', ' + num(per.waiting) + ' warten' : ''), 'bb-tree-sub'));
            } else if (cov.total) who.appendChild(c.el('div', 'Abdeckung dieses Ordners nach dem nächsten vollständigen Durchgang.', 'bb-tree-sub'));
            who.appendChild(c.el('div', src.recursive ? 'mit Unterordnern' : 'nur dieser Ordner', 'bb-tree-sub'));
            if (g.length) {
                // An older setting: groups sent with the files take them out of their Datenzugriff rule.
                var old = c.el('div', 'Setzt noch eigene Gruppen (' + g.join(', ') + '); sie gehen den Regeln aus Datenzugriff vor. ', 'bb-tree-sub ix-warn-text');
                old.appendChild(c.button('Datenzugriff gelten lassen', 'bb-link', function () {
                    var all = folderBody(p); all[i].access_groups = [];
                    act(c, 'Datenzugriff gelten lassen', ['«' + src.path + '» schickt keine eigenen Gruppen mehr mit.',
                        'Neue und geänderte Dateien bekommen ihre Rechte aus Datenzugriff.',
                        'Schon indexierte Dateien behalten ihre Rechte, bis sie in Datenzugriff geändert werden.'], API + '/profile', { folders: all });
                }));
                who.appendChild(old);
            }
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
        var own = (p.windows || []).map(function (w) { return { start_local: w[0], end_local: w[1] }; });
        t.appendChild(segment(c, 'Zeitfenster', state.presets.schedule.map(function (x) { return [x.key, x.label]; })
            .concat([['eigene', 'Eigene Zeitfenster']]), own.length ? 'eigene' : p.schedule, function (v) {
            if (v === 'eigene') { addWindow(c, own); return; }
            act(c, 'Zeitfenster ändern', ['Es wird «' + label(state.presets.schedule, v) + '» gelesen.'], API + '/profile', { schedule: v, windows: [] }); }));
        if (own.length) {
            var wl = c.el('ul', null, 'bb-list ix-windows');
            own.forEach(function (w, i) {
                var li = c.el('li', null, 'ix-window');
                li.appendChild(c.el('span', w.start_local + ' – ' + w.end_local + ' Uhr', 'ix-grow'));
                li.appendChild(c.button('Entfernen', 'bb-link', function () {
                    var rest = own.slice(); rest.splice(i, 1);
                    act(c, 'Zeitfenster entfernen', rest.length ? ['Es wird nur noch in ' + rest.map(function (x) { return x.start_local + '–' + x.end_local; }).join(', ') + ' gelesen.']
                                                               : ['Ohne eigenes Zeitfenster gilt wieder «Nachts (19–06 Uhr)».'],
                        API + '/profile', rest.length ? { schedule: 'continuous', windows: rest } : { schedule: 'nightly', windows: [] });
                }));
                wl.appendChild(li);
            });
            t.appendChild(wl);
            var wa = c.el('div', null, 'bb-acts');
            wa.appendChild(c.button('Zeitfenster hinzufügen', 'bb-btn', function () { addWindow(c, own); }));
            t.appendChild(wa);
        }
        if (state.version) t.appendChild(c.el('p', 'Aktuell Version ' + state.version + '.', 'bb-muted'));
    }
    // Another time window: start and end; one may run over midnight (19:00 – 06:00). Gelesen wird in jedem davon.
    function addWindow(c, own) {
        var k = c.card('Zeitfenster hinzufügen'), row = c.el('div', null, 'ix-seg-row');
        var from = c.el('input'), to = c.el('input'); from.type = to.type = 'time'; from.value = '19:00'; to.value = '06:00';
        from.setAttribute('aria-label', 'Beginn'); to.setAttribute('aria-label', 'Ende');
        row.appendChild(c.el('span', 'Von', 'ix-seg-title')); row.appendChild(from); row.appendChild(c.el('span', 'bis')); row.appendChild(to);
        k.content.appendChild(row);
        k.content.appendChild(c.el('p', 'Gelesen wird, solange eines der Zeitfenster offen ist. Über Mitternacht geht auch.', 'bb-muted'));
        k.bar.appendChild(c.button('Abbrechen', 'bb-btn', c.closeCard));
        k.bar.appendChild(c.button('Weiter', 'bb-btn bb-btn-main', function () {
            if (!from.value || !to.value || from.value === to.value) { k.fail('Beginn und Ende angeben, verschieden.'); return; }
            var all = own.concat([{ start_local: from.value, end_local: to.value }]);
            act(c, 'Zeitfenster hinzufügen', ['Gelesen wird in: ' + all.map(function (x) { return x.start_local + '–' + x.end_local; }).join(', ') + '.'],
                API + '/profile', { schedule: 'continuous', windows: all });
        }));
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
        k.content.appendChild(c.el('p', 'Wer die Dateien sieht, regelt Datenzugriff.', 'bb-muted'));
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
            var all = folderBody(p).concat([{ path: chosen, recursive: box.checked, access_groups: [] }]);
            act(c, 'Ordner hinzufügen', ['«' + chosen + '» wird indexiert' + (box.checked ? ', mit Unterordnern' : '') + '.',
                'Wer die Dateien sieht, regelt Datenzugriff.'], API + '/profile', { folders: all });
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
        (state.reasons || []).forEach(function (x) {
            if (x.key !== 'removals_held') return;
            var w = c.el('div', null, 'bb-acts');
            w.appendChild(c.el('span', num(x.count) + ' Dokumente fehlen in den Ordnern und warten aufs Entfernen aus Knovas. ', 'bb-muted'));
            w.appendChild(c.button('Entfernen freigeben', 'bb-btn bb-btn-danger', function () {
                act(c, num(x.count) + ' Dokumente entfernen',
                    ['Der Knovas Connector findet sie in den Ordnern nicht mehr.', 'Der nächste Durchgang entfernt sie aus Knovas.',
                     'Ändert sich die Zahl vorher, wird erneut gefragt.'], API + '/removals/approve', { count: x.count }); }));
            s.appendChild(w);
        });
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
            if (k.name === 'Extraktor aktuell' && !k.ok) {
                var held = (state.reasons || []).some(function (x) { return x.key === 'removals_held'; });
                if (held) li.appendChild(c.el('span', ' · erst unter «Lauf» das Entfernen freigeben', 'bb-muted'));
                else li.appendChild(c.button('Neu extrahieren', 'bb-btn bb-btn-main ix-fix', function () {
                    act(c, 'Neu extrahieren', ['Der Knovas Connector liest diese Dokumente mit dem aktuellen Extraktor neu.',
                        'Er arbeitet sie nach und nach ab, neben den neuen Dokumenten.'], API + '/reextract'); }));
            }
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
        brainSection(c);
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
