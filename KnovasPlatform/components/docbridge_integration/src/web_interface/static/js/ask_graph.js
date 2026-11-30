/* Knovas Assistent, <<Wissensgraph>> (PMVP-20 brain-graph): the block "Im Wissensgraphen" under an answer, drawn as
   a story the viewer can follow (2026-11-30, the investor-pitch look).

   ask.html puts the answer's graph (assistant_routes.shown_graph: nodes with label, type, cited, passage, kind, href;
   edges with from, to, relation; story: assistant.graph_steps.steps_for) into the data-graph attribute of
   .ask-graph-canvas, and a plain list of the nodes under it. Here the graph is drawn as an inline SVG and the list is
   hidden; without this script (or when the data does not parse) the list stays.

   The layout is deterministic (plan): the question's subject on the left, the path to the answer running left to
   right on one row (the spine: the subject, the hub, then the nodes lit first and joined to the hub, at most
   ROW1_MAX), thick Knovas-blue lines; every other node on a second row below the hub (a third only when the second
   would hold more than ROW_MAX), joined to the hub by an orthogonal bus (trunk, bar, drops), drawn lighter. Each
   edge carries a pill with its relation, led by the number of the step it belongs to. An edge whose relation means
   an exclusion (EXCLUSION) is orange and dashed. Colours by type (the palette and the hash of the views page,
   static/js/views_core.js, so a type keeps its colour). Without a story (an older answer): the subject is the first
   cited node, the hub the node with the most edges, everything one step.

   The steps play once when the drawing first comes into view (each STEP_MS after the previous one: lines draw along
   their length, nodes and pills fade in), ending with everything shown; under prefers-reduced-motion everything shows
   at once. Under the drawing a quiet line: a dot per step (pressed: that step highlighted), the caption (aria-live)
   and "Nochmals abspielen". Hovering or focusing a finding of the same answer ([data-step="n"] inside the .ask-turn)
   highlights its step; a click on [data-graph-step="n"] (or a dot) keeps it highlighted until clicked again; the
   findings of the step shown carry is-step-current. window.KnovasAskGraph.show(element, n) does the same from
   outside (n 0 or null: everything).

   A node with an address (its dossier, built by the route with url_for while the Brain views are on) is a link that
   opens it in a new tab; any other address is refused. No markup is written from text: every element is created,
   every text is a text node. */
(function () {
    'use strict';

    var SVG_NS = 'http://www.w3.org/2000/svg';
    var PALETTE = [
        '#1A45C7', '#1a6b4a', '#9a3412', '#6d28d9', '#0f766e', '#b45309',
        '#be123c', '#4d7c0f', '#0369a1', '#7c2d12', '#a21caf', '#334155'
    ];
    // An edge whose relation names an exclusion (an information barrier) is drawn orange and dashed.
    var EXCLUSION = /ausgeschlossen|schranke/i;
    var ROW1_MAX = 3;
    var ROW_MAX = 5;
    var MAX_DRAWN = ROW1_MAX + 2 * ROW_MAX;
    var STEP_MS = 700;
    // Sizes 2026-11-30 (the founder: "the items are so large and the box is so small"): about a sixth smaller.
    var PAD = 18;
    var R_NODE = 11;
    var R_HUB = 14;
    // Estimated widths of a letter (CSS pixels): a name (13px, 600), a sublabel (11.5px), a pill's text (12px, 600).
    var NAME_W = 7.1;
    var SUB_W = 5.9;
    var PILL_W = 6.6;
    var PILL_H = 21;
    // The line heights of a node's name and of its sublabel.
    var NAME_H = 16;
    var SUB_H = 14;
    var RELATION_CHARS = 24;
    var registry = [];

    var hash = function (text) {
        var h = 2166136261;
        for (var i = 0; i < text.length; i += 1) {
            h ^= text.charCodeAt(i);
            h = Math.imul(h, 16777619);
        }
        return h >>> 0;
    };
    var colour = function (type) { return PALETTE[hash(String(type || '')) % PALETTE.length]; };
    var cut = function (text, most) {
        var value = String(text || '');
        return value.length <= most ? value : value.slice(0, Math.max(most - 1, 1)).replace(/\s+$/, '') + '\u2026';
    };
    // Only an address of the app itself: one path, never another site or a script.
    var ownAddress = function (href) {
        return typeof href === 'string' && href.charAt(0) === '/' && href.charAt(1) !== '/' &&
            href.indexOf('\\') === -1;
    };
    var isExclusion = function (relation) { return EXCLUSION.test(String(relation || '')); };
    var edgeKey = function (from, to, relation) { return from + '\u0001' + to + '\u0001' + (relation || ''); };

    // A text in at most ``lines`` lines of at most ``most`` letters, broken between words; the last one cut.
    var wrapWords = function (text, most, lines) {
        var words = String(text || '').split(/\s+/).filter(Boolean);
        var out = [];
        var line = '';
        for (var i = 0; i < words.length; i += 1) {
            var next = line ? line + ' ' + words[i] : words[i];
            if (next.length <= most || !line) { line = next; continue; }
            out.push(line);
            line = words[i];
            if (out.length === lines - 1) { line = words.slice(i).join(' '); break; }
        }
        if (line) out.push(line);
        return out.map(function (one) { return cut(one, most); });
    };

    /* The story: the steps (each {n, title, flag, nodes, edges}), the subject and the hub, from graph.story, or the
       fallback of an older answer (one step of everything). */
    var storyOf = function (graph) {
        var byId = {};
        graph.nodes.forEach(function (node) { byId[node.id] = node; });
        var edges = (graph.edges || []).filter(function (e) { return byId[e.from] && byId[e.to] && e.from !== e.to; });
        var degree = {};
        edges.forEach(function (e) {
            degree[e.from] = (degree[e.from] || 0) + 1;
            degree[e.to] = (degree[e.to] || 0) + 1;
        });
        var story = graph.story;
        var steps = [];
        if (story && Array.isArray(story.steps)) {
            story.steps.forEach(function (step) {
                if (!step || !Array.isArray(step.nodes)) return;
                var nodes = step.nodes.filter(function (id) { return byId[id]; });
                if (!nodes.length) return;
                steps.push({ n: steps.length + 1, title: String(step.title || ''), flag: step.flag === true,
                    nodes: nodes, edges: (Array.isArray(step.edges) ? step.edges : []).filter(function (e) {
                        return Array.isArray(e) && byId[e[0]] && byId[e[1]];
                    }) });
            });
        }
        var hub = story && byId[story.hub] ? story.hub : null;
        if (!hub) {
            var best = -1;
            graph.nodes.forEach(function (node) {
                var score = (degree[node.id] || 0) * 2 + (node.cited ? 1 : 0);
                if (score > best) { best = score; hub = node.id; }
            });
        }
        var subject = story && byId[story.subject] ? story.subject : null;
        if (!subject) {
            var cited = graph.nodes.filter(function (node) { return node.cited; });
            subject = steps.length ? steps[0].nodes[0] : (cited.length ? cited[0].id : graph.nodes[0].id);
        }
        if (!steps.length) {
            steps.push({ n: 1, title: '', flag: false, nodes: graph.nodes.map(function (node) { return node.id; }),
                edges: edges.map(function (e) { return [e.from, e.to, e.relation]; }) });
        }
        return { steps: steps, subject: subject, hub: hub, edges: edges, byId: byId };
    };

    /* Where everything goes, for a drawing ``width`` wide (CSS pixels = SVG units). Returns {width, height, rows,
       nodes: [{id, node, x, y, r, row, step, always}], edges: [{from, to, relation, kind (spine, drop, line, arc),
       step, exclusion, d, pill: {x, y}}], trunk: {d, step} or null, steps, subject, hub}. Pure. */
    var plan = function (graph, width) {
        var s = storyOf(graph);
        var byId = s.byId;
        var nodeStep = {};
        var edgeStep = {};
        s.steps.forEach(function (step) {
            step.nodes.forEach(function (id) { if (!nodeStep[id]) nodeStep[id] = step.n; });
            step.edges.forEach(function (e) {
                var key = edgeKey(e[0], e[1], e[2]);
                if (!edgeStep[key]) edgeStep[key] = step.n;
            });
        });
        var joinedToHub = {};
        s.edges.forEach(function (e) {
            if (e.from === s.hub) joinedToHub[e.to] = true;
            if (e.to === s.hub) joinedToHub[e.from] = true;
        });
        var graphOrder = {};
        graph.nodes.forEach(function (node, i) { graphOrder[node.id] = i; });
        var lit = function (id) { return nodeStep[id] || 1e6; };
        var byLit = function (a, b) { return lit(a) - lit(b) || graphOrder[a] - graphOrder[b]; };

        // The nodes drawn: the subject, the hub, the lit ones; then the assistant's selection or the rest, the hub's
        // neighbours first; at most MAX_DRAWN.
        var drawn = [];
        var add = function (id) { if (byId[id] && drawn.indexOf(id) === -1 && drawn.length < MAX_DRAWN) drawn.push(id); };
        add(s.subject);
        add(s.hub);
        Object.keys(nodeStep).sort(byLit).forEach(add);
        var context = graph.view && Array.isArray(graph.view.nodes) && graph.view.nodes.length >= 2 ?
            graph.view.nodes : graph.nodes.map(function (node) { return node.id; });
        // Context beyond the findings only when the findings stand on fewer than three nodes: a graph is helpful
        // when everything in it backs a finding (the founder's live test, 2026-11-30).
        if (Object.keys(nodeStep).length < 3) {
            context.filter(function (id) { return joinedToHub[id]; }).forEach(add);
            context.forEach(add);
        }

        // The rows: the spine, then the rest by the step that lights them first.
        var row1 = [s.subject];
        if (s.hub !== s.subject) {
            row1.push(s.hub);
            drawn.filter(function (id) { return row1.indexOf(id) === -1 && joinedToHub[id] && nodeStep[id]; })
                .sort(byLit).forEach(function (id) { if (row1.length < ROW1_MAX) row1.push(id); });
        }
        var others = drawn.filter(function (id) { return row1.indexOf(id) === -1; }).sort(byLit);
        var rows = [row1];
        if (others.length) rows.push(others.slice(0, ROW_MAX));
        if (others.length > ROW_MAX) rows.push(others.slice(ROW_MAX));

        var inner = Math.max(width - 2 * PAD, 120);
        var top = 12 + 2 * NAME_H + SUB_H + 10;          // two lines of name, a sublabel, the gap to the node
        var y1 = top + R_HUB;
        var busY = y1 + R_HUB + 22;
        var y2 = busY + 66;
        var y3 = y2 + 112;
        var rowY = [y1, y2, y3];
        var placed = {};
        var out = [];
        rows.forEach(function (row, k) {
            var slot = inner / row.length;
            row.forEach(function (id, i) {
                var x = row.length === 1 && k === 0 ? width / 2 : PAD + slot * (i + 0.5);
                var r = id === s.hub ? R_HUB : R_NODE;
                placed[id] = { id: id, node: byId[id], x: Math.round(x), y: rowY[k], r: r, row: k + 1,
                    step: nodeStep[id] || 0, always: id === s.hub || id === s.subject,
                    chars: Math.max(Math.floor((slot - 10) / NAME_W), 8),
                    subChars: Math.max(Math.floor((slot - 10) / SUB_W), 8) };
                out.push(placed[id]);
            });
        });
        var hub = placed[s.hub];
        var last = rows.length - 1;
        var height = rowY[last] + (last === 0 ? R_HUB + 14 : R_NODE + 12 + 2 * NAME_H + SUB_H + 8);

        // The edges: the spine between neighbours on the first row, the bus drops to the second, the rest straight
        // (or an arc under the first row between two of its nodes that are not neighbours).
        var edges = [];
        var pairs = {};
        var drops = rows.length > 1 && hub ? rows[1].filter(function (id) { return joinedToHub[id]; }) : [];
        var dropFrom = {};
        drops.forEach(function (id) {
            var x = placed[id].x;
            var nearer = drops.filter(function (o) {
                var ox = placed[o].x;
                return o !== id && (x < hub.x ? ox > x && ox <= hub.x : ox < x && ox >= hub.x);
            }).map(function (o) { return placed[o].x; });
            dropFrom[id] = nearer.length ? (x < hub.x ? Math.max.apply(null, nearer) : Math.min.apply(null, nearer))
                : hub.x;
        });
        // One edge per pair of nodes, one that belongs to a step first (a derived relation often stands twice,
        // once each way: "moeglicherweise identisch").
        var stepped = function (e) { return edgeStep[edgeKey(e.from, e.to, e.relation)] ? 0 : 1; };
        s.edges.slice().sort(function (x, y) { return stepped(x) - stepped(y); }).forEach(function (e) {
            var a = placed[e.from], b = placed[e.to];
            if (!a || !b) return;
            var pairKey = [e.from, e.to].sort().join('\u0001');
            if (pairs[pairKey]) return;
            var k = pairs[pairKey] = 1;
            var item = { from: e.from, to: e.to, relation: e.relation || '', exclusion: isExclusion(e.relation),
                step: edgeStep[edgeKey(e.from, e.to, e.relation)] || 0, kind: 'line', d: '', pill: null };
            var shift = (k - 1) * (PILL_H + 4);
            var other = a === hub ? b : (b === hub ? a : null);
            var ia = row1.indexOf(e.from), ib = row1.indexOf(e.to);
            if (ia >= 0 && ib >= 0 && Math.abs(ia - ib) === 1) {
                var left = a.x < b.x ? a : b, right = a.x < b.x ? b : a;
                item.kind = 'spine';
                item.d = 'M' + (left.x + left.r) + ',' + y1 + ' H' + (right.x - right.r);
                item.pill = { x: Math.round((left.x + right.x) / 2), y: y1 + shift };
            } else if (other && other.row === 2) {
                item.kind = 'drop';
                item.d = 'M' + dropFrom[other.id] + ',' + busY + ' H' + other.x + ' V' + (other.y - other.r);
                // Neighbouring drops closer than a label is wide: their labels alternate between two heights, so
                // no two cover each other (the founder's preview, 2026-11-30).
                var crowded = inner / rows[1].length < 160;
                var place = rows[1].indexOf(other.id);
                item.pill = { x: other.x, y: (crowded ? busY + (place % 2 ? 42 : 17) : busY + 29) + shift };
            } else if (ia >= 0 && ib >= 0) {
                // Two nodes of the spine with the hub between them: the spine already joins them; an arc under it
                // would only cross the labels of the second row (the founder's live test, 2026-11-30).
                var ih = row1.indexOf(s.hub);
                if (ih > Math.min(ia, ib) && ih < Math.max(ia, ib)) return;
                var lo = a.x < b.x ? a : b, hi = a.x < b.x ? b : a;
                item.kind = 'arc';
                item.d = 'M' + lo.x + ',' + (y1 + lo.r) + ' Q' + Math.round((lo.x + hi.x) / 2) + ',' + (y1 + 96) +
                    ' ' + hi.x + ',' + (y1 + hi.r);
                item.pill = { x: Math.round((lo.x + hi.x) / 2), y: y1 + 48 + shift };
            } else {
                var dx = b.x - a.x, dy = b.y - a.y, len = Math.sqrt(dx * dx + dy * dy) || 1;
                item.d = 'M' + Math.round(a.x + dx / len * a.r) + ',' + Math.round(a.y + dy / len * a.r) + ' L' +
                    Math.round(b.x - dx / len * b.r) + ',' + Math.round(b.y - dy / len * b.r);
                // A plain line carries no label unless it is an exclusion: labels belong to the path and the drops.
                item.pill = item.exclusion ? { x: Math.round((a.x + b.x) / 2), y: Math.round((a.y + b.y) / 2) + shift }
                    : null;
            }
            edges.push(item);
        });
        // Three or more drops with the same relation and step: one label says it for all of them (the founder,
        // 2026-11-30: the graph looked overfilled); the one nearest the trunk keeps it.
        var sameDrops = {};
        edges.forEach(function (e) {
            if (e.kind !== 'drop' || !e.pill || e.exclusion) return;
            var key = e.relation + '' + e.step;
            (sameDrops[key] = sameDrops[key] || []).push(e);
        });
        Object.keys(sameDrops).forEach(function (key) {
            var group = sameDrops[key];
            if (group.length < 3 || !hub) return;
            var near = function (e) { var n = placed[e.from === s.hub ? e.to : e.from]; return Math.abs(n.x - hub.x); };
            group.sort(function (x, y) { return near(x) - near(y); });
            group.forEach(function (e, i) {
                if (i > 0) { e.pill = null; return; }
                e.pill.y = busY + 29;                     // alone now: no need to step aside
            });
        });
        var trunk = null;
        if (hub && edges.some(function (e) { return e.kind === 'drop'; })) {
            var dropSteps = edges.filter(function (e) { return e.kind === 'drop' && e.step; })
                .map(function (e) { return e.step; });
            trunk = { d: 'M' + hub.x + ',' + (hub.y + hub.r) + ' V' + busY,
                step: dropSteps.length ? Math.min.apply(null, dropSteps) : 0 };
        }
        return { width: width, height: height, rows: rows.length, nodes: out, edges: edges, trunk: trunk,
            steps: s.steps, subject: s.subject, hub: s.hub };
    };

    /* What an element of a step shows in a mode: 'on', 'off' (not yet played), 'dim', 'past' (an earlier step while a
       later one is highlighted) or 'context' (in no step, at rest). ``always``: the hub and the subject. */
    var visibility = function (step, always, mode) {
        if (always) return 'on';
        if (mode.kind === 'play') return step && step <= mode.upto ? 'on' : 'off';
        if (mode.kind === 'focus') {
            if (step === mode.n) return 'on';
            return step && step < mode.n ? 'past' : 'dim';
        }
        return step ? 'on' : 'context';
    };
    var STATES = ['is-off', 'is-dim', 'is-past', 'is-context'];

    var make = function (tag, attrs, parent) {
        var element = document.createElementNS(SVG_NS, tag);
        Object.keys(attrs || {}).forEach(function (key) { element.setAttribute(key, String(attrs[key])); });
        if (parent) parent.appendChild(element);
        return element;
    };
    var html = function (tag, className, parent) {
        var element = document.createElement(tag);
        if (className) element.className = className;
        if (parent) parent.appendChild(element);
        return element;
    };
    var say = function (parent, text) {
        parent.appendChild(document.createTextNode(String(text)));
        return parent;
    };

    var nameOf = function (node) {
        var words = (node.type ? node.type + ': ' : '') + node.label;
        if (node.kind === 'count') words = 'Abfrage: ' + node.label + (node.query ? ' (' + node.query + ')' : '');
        else if (node.type && node.label === node.type) words = node.type + ' (verbindet)';
        if (node.passage) words += ', Quelle ' + node.passage;
        if (ownAddress(node.href)) words += ', Dossier \u00f6ffnen';
        return words;
    };

    /* One drawing of the plan: returns {svg, items: [{el, step, always, wire}]}. */
    var scene = function (p) {
        var svg = make('svg', {
            'class': 'ask-graph-svg', viewBox: '0 0 ' + p.width + ' ' + p.height, width: '100%',
            preserveAspectRatio: 'xMidYMin meet', role: 'group',
            'aria-label': 'Ausschnitt aus dem Wissensgraphen: ' + p.nodes.length + ' Knoten, ' + p.edges.length +
                ' Verbindungen, ' + p.steps.length + (p.steps.length === 1 ? ' Schritt.' : ' Schritte.')
        });
        var under = make('g', { 'class': 'ask-graph-underlays' }, svg);
        var wires = make('g', { 'class': 'ask-graph-wires' }, svg);
        var nodeLayer = make('g', { 'class': 'ask-graph-nodes' }, svg);
        var pills = make('g', { 'class': 'ask-graph-pills' }, svg);
        var items = [];
        var byId = {};
        p.nodes.forEach(function (n) { byId[n.id] = n; });
        var wire = function (d, classes, parent, draws) {
            var attrs = { 'class': classes, d: d };
            if (draws) attrs.pathLength = 1;
            return make('path', attrs, parent);
        };
        if (p.trunk) {
            var t = wire(p.trunk.d, 'ask-graph-wire is-branch is-draws', wires, true);
            items.push({ el: t, step: p.trunk.step, always: false });
        }
        p.edges.forEach(function (e) {
            var from = byId[e.from].node, to = byId[e.to].node;
            var kind = e.kind === 'spine' ? 'is-spine' : 'is-branch';
            var label = e.relation + ': ' + from.label + ' \u2192 ' + to.label;
            var g = make('g', { 'class': 'ask-graph-edge ' + kind + (e.exclusion ? ' is-excl' : ''),
                'aria-label': label }, wires);
            say(make('title', {}, g), label);
            if (e.kind === 'spine' && !e.exclusion) {
                items.push({ el: wire(e.d, 'ask-graph-underlay is-draws', under, true), step: e.step, always: false });
            }
            wire(e.d, 'ask-graph-wire ' + kind + (e.exclusion ? ' is-excl' : ' is-draws'), g, !e.exclusion);
            items.push({ el: g, step: e.step, always: false });
            if (!e.pill || !e.relation) return;
            var pill = make('g', { 'class': 'ask-graph-pill ' + kind + (e.exclusion ? ' is-excl' : ''),
                'aria-hidden': 'true' }, pills);
            var words = cut(String(e.relation).replace(/_/g, ' '), RELATION_CHARS);   // gericht_behoerde: gericht behoerde
            var badge = e.step ? 19 : 0;
            var w = Math.round(words.length * PILL_W + 16 + badge);
            var x0 = e.pill.x - w / 2;
            make('rect', { 'class': 'ask-graph-pill-box', x: x0, y: e.pill.y - PILL_H / 2, width: w, height: PILL_H,
                rx: PILL_H / 2 }, pill);
            if (e.step) {
                make('circle', { 'class': 'ask-graph-pill-badge', cx: x0 + 3 + 8, cy: e.pill.y, r: 7.5 }, pill);
                say(make('text', { 'class': 'ask-graph-pill-num', x: x0 + 11, y: e.pill.y, 'text-anchor': 'middle',
                    'dominant-baseline': 'central' }, pill), e.step);
            }
            say(make('text', { 'class': 'ask-graph-pill-text', x: x0 + 8 + badge + (w - 16 - badge) / 2,
                y: e.pill.y, 'text-anchor': 'middle', 'dominant-baseline': 'central' }, pill), words);
            items.push({ el: pill, step: e.step, always: false, pill: true });
        });
        p.nodes.forEach(function (n) {
            var node = n.node;
            var kind = n.id === p.hub ? ' is-hub' : '';
            var item;
            if (ownAddress(node.href)) {
                item = make('a', { 'class': 'ask-graph-node is-link' + kind, target: '_blank', rel: 'noopener' },
                    nodeLayer);
                item.setAttribute('href', node.href);
            } else {
                item = make('g', { 'class': 'ask-graph-node' + kind, tabindex: 0, role: 'img' }, nodeLayer);
            }
            item.setAttribute('aria-label', nameOf(node));
            item.setAttribute('transform', 'translate(' + n.x + ',' + n.y + ')');
            say(make('title', {}, item), nameOf(node));
            var tint = colour(node.type);
            make('circle', { 'class': 'ask-graph-halo', r: n.r + 7, fill: tint }, item);
            make('circle', { 'class': 'ask-graph-dot', r: n.r, fill: tint }, item);
            var unnamed = node.type && node.label === node.type && node.kind !== 'count';
            var lines = wrapWords(node.label, n.chars, 2);
            var sub = unnamed ? '' : cut(node.kind === 'count' ? (node.query || '') : (node.type || ''), n.subChars);
            var above = n.row === 1;
            var y = above ? -(n.r + 10) - (sub ? SUB_H : 0) - (lines.length - 1) * NAME_H : n.r + 18;
            lines.forEach(function (line, i) {
                say(make('text', { 'class': 'ask-graph-name' + (unnamed ? ' is-unnamed' : ''), x: 0, y: y + i * NAME_H,
                    'text-anchor': 'middle' }, item), line);
            });
            if (sub) {
                say(make('text', { 'class': 'ask-graph-sub', x: 0, y: y + (lines.length - 1) * NAME_H + SUB_H,
                    'text-anchor': 'middle' }, item), sub);
            }
            items.push({ el: item, step: n.step, always: n.always });
        });
        // A link's own drag (of its address) would start instead of a click.
        svg.addEventListener('dragstart', function (event) { event.preventDefault(); });
        return { svg: svg, items: items };
    };

    /* The legend: a dot per type drawn, the spine, the exclusion when one is drawn. */
    var legend = function (p) {
        var list = html('ul', 'ask-graph-legend');
        var key = function (swatchClass, tint, words) {
            var item = html('li', '', list);
            var swatch = html('span', 'ask-graph-swatch ' + swatchClass, item);
            swatch.setAttribute('aria-hidden', 'true');
            if (tint) swatch.style.backgroundColor = tint;
            say(item, words);
        };
        var seen = {};
        p.nodes.forEach(function (n) {
            var type = n.node.type;
            if (!type || seen[type]) return;
            seen[type] = true;
            key('is-type', colour(type), type);
        });
        if (p.edges.some(function (e) { return e.kind === 'spine'; })) key('is-spine-key', '', 'Weg zur Antwort');
        if (p.edges.some(function (e) { return e.exclusion; })) key('is-excl-key', '', 'Informationsschranke');
        return list;
    };

    var reducedMotion = function () {
        try {
            return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
        } catch (err) {
            return false;
        }
    };

    /* The block's drawing and its quiet line; returns the controller {show(n), play()}. */
    var draw = function (canvas, graph) {
        var turn = canvas.closest ? canvas.closest('.ask-turn') : null;
        var stage = html('div', 'ask-graph-stage', canvas);
        var bar = html('div', 'ask-graph-bar', canvas);
        var dots = html('div', 'ask-graph-dots', bar);
        dots.setAttribute('role', 'group');
        dots.setAttribute('aria-label', 'Schritte');
        var caption = html('p', 'ask-graph-step', bar);
        caption.setAttribute('aria-live', 'polite');
        var eyebrow = html('span', 'ask-graph-step-eyebrow', caption);
        var headline = html('span', 'ask-graph-step-title', caption);
        var replay = html('button', 'ask-graph-replay', bar);
        replay.type = 'button';
        say(replay, 'Nochmals abspielen');
        var keys = null;
        var current = null;
        var mode = { kind: 'rest' };
        var sticky = 0;
        var timers = [];
        var width = 0;

        var steps = function () { return current ? current.plan.steps : []; };
        var dotEls = [];
        var apply = function () {
            if (!current) return;
            current.items.forEach(function (it) {
                var state = visibility(it.step, it.always, mode);
                STATES.forEach(function (name) { it.el.classList.toggle(name, name === 'is-' + state); });
            });
            var n = mode.kind === 'focus' ? mode.n : (mode.kind === 'play' ? mode.upto : 0);
            var step = n ? steps()[n - 1] : null;
            while (eyebrow.firstChild) eyebrow.removeChild(eyebrow.firstChild);
            while (headline.firstChild) headline.removeChild(headline.firstChild);
            if (step) {
                say(eyebrow, 'Schritt ' + n + ' von ' + steps().length);
                if (step.title) say(headline, step.title);
            } else if (steps().length > 1) {
                say(eyebrow, steps().length + ' Schritte');
            }
            caption.classList.toggle('is-flag', !!(step && step.flag));
            dotEls.forEach(function (dot, i) {
                dot.setAttribute('aria-pressed', mode.kind === 'focus' && sticky === i + 1 ? 'true' : 'false');
                dot.classList.toggle('is-current', n === i + 1);
                dot.classList.toggle('is-flag', !!steps()[i].flag);
            });
            if (turn) {
                Array.prototype.forEach.call(turn.querySelectorAll('[data-step]'), function (el) {
                    el.classList.toggle('is-step-current', !!n && el.getAttribute('data-step') === String(n));
                });
            }
        };
        var stop = function () {
            timers.forEach(clearTimeout);
            timers = [];
            canvas.classList.remove('is-playing');
        };
        var rest = function () {
            mode = sticky ? { kind: 'focus', n: sticky } : { kind: 'rest' };
            apply();
        };
        var focusStep = function (n) {
            stop();
            mode = n ? { kind: 'focus', n: n } : { kind: 'rest' };
            apply();
        };
        var play = function () {
            stop();
            sticky = 0;
            var total = steps().length;
            if (reducedMotion() || total < 1) { rest(); return; }
            canvas.classList.add('is-playing');
            mode = { kind: 'play', upto: 0 };
            apply();
            for (var k = 1; k <= total; k += 1) {
                timers.push(setTimeout((function (upto) {
                    return function () { mode = { kind: 'play', upto: upto }; apply(); };
                }(k)), 250 + (k - 1) * STEP_MS));
            }
            timers.push(setTimeout(function () { canvas.classList.remove('is-playing'); rest(); },
                250 + total * STEP_MS + 400));
        };

        var render = function () {
            width = Math.max(Math.round(canvas.clientWidth || 0), 300);
            if (width < 310 && !(canvas.clientWidth > 0)) width = 600;
            var p = plan(graph, width);
            var drawn = scene(p);
            while (stage.firstChild) stage.removeChild(stage.firstChild);
            stage.appendChild(drawn.svg);
            current = { plan: p, items: drawn.items };
            if (keys) canvas.removeChild(keys);
            keys = legend(p);
            canvas.insertBefore(keys, bar);
            while (dots.firstChild) dots.removeChild(dots.firstChild);
            dotEls = p.steps.map(function (step) {
                var dot = html('button', 'ask-graph-dot-button', dots);
                dot.type = 'button';
                dot.setAttribute('aria-label', 'Schritt ' + step.n + (step.title ? ': ' + step.title : ''));
                dot.title = dot.getAttribute('aria-label');
                dot.addEventListener('click', function () { toggle(step.n); });
                return dot;
            });
            bar.hidden = p.steps.length < 2;
            apply();
        };
        var toggle = function (n) {
            sticky = sticky === n ? 0 : n;
            focusStep(sticky);
        };
        replay.addEventListener('click', play);

        render();
        if (turn) {
            Array.prototype.forEach.call(turn.querySelectorAll('[data-step]'), function (el) {
                var n = parseInt(el.getAttribute('data-step'), 10);
                if (!(n > 0)) return;
                var enter = function () { if (n <= steps().length) focusStep(n); };
                var leave = function () { rest(); };
                el.addEventListener('mouseenter', enter);
                el.addEventListener('focusin', enter);
                el.addEventListener('mouseleave', leave);
                el.addEventListener('focusout', leave);
            });
            turn.addEventListener('click', function (event) {
                var target = event.target && event.target.closest ? event.target.closest('[data-graph-step]') : null;
                if (!target || !turn.contains(target)) return;
                var n = parseInt(target.getAttribute('data-graph-step'), 10);
                if (n > 0 && n <= steps().length) toggle(n);
            });
        }
        // Play once when the drawing first comes into view.
        var started = false;
        var begin = function () { if (!started) { started = true; play(); } };
        if (!reducedMotion() && typeof IntersectionObserver === 'function' && steps().length > 0) {
            mode = { kind: 'play', upto: 0 };
            apply();
            var watch = new IntersectionObserver(function (entries) {
                if (entries.some(function (entry) { return entry.isIntersecting; })) {
                    watch.disconnect();
                    begin();
                }
            }, { threshold: 0.35 });
            watch.observe(canvas);
        } else {
            begin();
        }
        // A new width (a turned phone, a resized window): the drawing again, in the mode it was in.
        var resized = null;
        window.addEventListener('resize', function () {
            clearTimeout(resized);
            resized = setTimeout(function () {
                if (Math.abs((canvas.clientWidth || 0) - width) > 40 && canvas.clientWidth > 0) render();
            }, 200);
        });
        return {
            show: function (n) {
                var k = parseInt(n, 10);
                sticky = k > 0 && k <= steps().length ? k : 0;
                focusStep(sticky);
            },
            play: play
        };
    };

    var start = function (block) {
        var canvas = block.querySelector('.ask-graph-canvas[data-graph]');
        var list = block.querySelector('.ask-graph-list');
        if (!canvas || canvas.getAttribute('data-drawn') === 'yes') return;
        try {
            var graph = JSON.parse(canvas.getAttribute('data-graph'));
            if (!graph || !Array.isArray(graph.nodes) || graph.nodes.length < 2) return;
            var controller = draw(canvas, graph);
            registry.push({ block: block, canvas: canvas, controller: controller });
            canvas.setAttribute('data-drawn', 'yes');
            if (list) list.hidden = true;
        } catch (err) {
            while (canvas.firstChild) canvas.removeChild(canvas.firstChild);   // the list stays
        }
    };

    // The graph of an element: the block or canvas itself, an element inside it, or the answer (.ask-turn) holding it.
    var controllerOf = function (element) {
        if (!element) return null;
        for (var i = 0; i < registry.length; i += 1) {
            var entry = registry[i];
            var turn = entry.canvas.closest ? entry.canvas.closest('.ask-turn') : null;
            if (entry.block === element || entry.block.contains(element) || (turn && (turn === element ||
                    element.contains && element.contains(entry.block)))) {
                return entry.controller;
            }
        }
        return null;
    };

    // The pure parts, for the tests (node runs this file with a stub document).
    globalThis.knovasAskGraph = { plan: plan, storyOf: storyOf, visibility: visibility, wrapWords: wrapWords,
        isExclusion: isExclusion, colour: colour, ownAddress: ownAddress, ROW1_MAX: ROW1_MAX, ROW_MAX: ROW_MAX };
    if (typeof window !== 'undefined') {
        window.KnovasAskGraph = {
            show: function (graphEl, n) {
                var controller = controllerOf(graphEl);
                if (controller) controller.show(n);
            },
            play: function (graphEl) {
                var controller = controllerOf(graphEl);
                if (controller) controller.play();
            }
        };
    }

    Array.prototype.forEach.call(document.querySelectorAll('.ask-graph'), function (block) {
        if (block.open) start(block);
        block.addEventListener('toggle', function () { if (block.open) start(block); });
    });
})();
