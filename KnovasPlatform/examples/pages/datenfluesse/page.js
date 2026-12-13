/* «Datenflüsse»: the data flows of the Brain as a page (AI center E16, the page kit's example).
 *
 * Reads with window.knovas.read only (as the person who opens the page): the hops (DataFlow) with their ends, entry
 * points, what they carry and their proof; the places the ends run in (deployed_in an Environment). Draws with DOM
 * methods and textContent only, styles from page.css: no innerHTML, no style attributes, no network.
 */
(function () {
  'use strict';
  var PLACED = ['Service', 'DataStore', 'Component', 'System'];
  var KIND = { Service: 'Dienst', DataStore: 'Datenspeicher', Component: 'Komponente', System: 'System',
               EntryPoint: 'Eingang', DataSet: 'Daten', Environment: 'Umgebung' };
  var PROOF = { ok: ['ok', 'belegt'], check: ['check', 'Prüfung offen'], bad: ['bad', 'unbelegt'] };
  var OUTSIDE = '@outside';
  var state = { flows: [], nodes: {}, lane: {}, eps: [], path: '@all', sel: null, notes: [] };

  function $(id) { return document.getElementById(id); }
  function el(tag, text, cls) {
    var e = document.createElement(tag);
    if (text !== undefined && text !== null) e.textContent = String(text);
    if (cls) e.className = cls;
    return e;
  }
  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }
  function name(id) { var n = state.nodes[id]; return n ? (n.name || n.facts.key || id) : '(nicht sichtbar)'; }
  function ends(flow, relation) {
    return flow.links.filter(function (l) { return l.relation === relation && l.direction === 'out'; });
  }
  function proof(flow) {
    var p = String(flow.facts.proof_state || '');
    if (PROOF[p]) return p;
    return ends(flow, 'evidenced_by').length ? 'ok' : 'bad';
  }
  function read(query) {
    return window.knovas.read(query).then(function (answer) {
      if (!answer.complete) state.notes.push(query.type + ': ' + (answer.incomplete_why || []).join(', '));
      answer.nodes.forEach(function (n) { state.nodes[n.id] = n; });
      return answer.nodes;
    });
  }

  function load() {
    var links = ['flows_from', 'flows_to', 'enters_via', 'carries', 'evidenced_by'].map(function (r) {
      return { relation: r, direction: 'out' };
    });
    var reads = [
      read({ type: 'DataFlow', facts: ['key', 'status', 'transport', 'trigger', 'encryption', 'crosses', 'proof_state'],
             links: links }).then(function (rows) { state.flows = rows; }),
      read({ type: 'EntryPoint', facts: ['key', 'status'] }).then(function (rows) { state.eps = rows; }),
      read({ type: 'Environment', facts: ['key'] })
    ].concat(PLACED.map(function (type) {
      return read({ type: type, facts: ['key'], links: [{ relation: 'deployed_in', direction: 'out' }] })
        .then(function (rows) {
          rows.forEach(function (n) {
            var env = n.links.filter(function (l) { return l.relation === 'deployed_in'; })[0];
            state.lane[n.id] = env ? env.id : OUTSIDE;
          });
        });
    }));
    Promise.all(reads).then(draw, function (error) {
      $('sum').textContent = 'Die Datenflüsse sind nicht lesbar: ' + (error && error.message ? error.message : '');
    });
  }

  /** The hops of one entry point, in route order: start where no other hop of the path ends. */
  function pathFlows(epId) {
    if (epId === '@all') return state.flows.slice();
    var mine = state.flows.filter(function (f) {
      return ends(f, 'enters_via').some(function (l) { return l.id === epId; });
    });
    var targets = {};
    mine.forEach(function (f) { ends(f, 'flows_to').forEach(function (l) { targets[l.id] = true; }); });
    var done = {}, out = [];
    var next = mine.filter(function (f) { return !ends(f, 'flows_from').some(function (l) { return targets[l.id]; }); });
    while (next.length) {
      var f = next.shift();
      if (done[f.id]) continue;
      done[f.id] = true;
      out.push(f);
      var to = ends(f, 'flows_to').map(function (l) { return l.id; });
      mine.forEach(function (g) {
        if (!done[g.id] && ends(g, 'flows_from').some(function (l) { return to.indexOf(l.id) >= 0; })) next.push(g);
      });
    }
    return out.concat(mine.filter(function (f) { return !done[f.id]; }));
  }

  function draw() {
    var select = $('path');
    clear(select);
    var all = el('option', 'Überblick: alle ' + state.flows.length + ' Abschnitte'); all.value = '@all';
    select.appendChild(all);
    state.eps.forEach(function (ep) {
      var o = el('option', (ep.name || ep.facts.key) + ' (' + pathFlows(ep.id).length + ')'); o.value = ep.id;
      select.appendChild(o);
    });
    select.value = state.path;
    select.onchange = function () { state.path = select.value; state.sel = null; render(); };
    $('sum').textContent = state.eps.length + ' Eingänge, ' + state.flows.length + ' Abschnitte.';
    if (state.notes.length) { $('note').hidden = false; $('note').textContent = 'Unvollständig gelesen: ' + state.notes.join('; '); }
    render();
  }

  function render() {
    var flows = pathFlows(state.path);
    var tally = { ok: 0, check: 0, bad: 0 };
    flows.forEach(function (f) { tally[proof(f)] += 1; });
    var t = $('tally');
    clear(t);
    Object.keys(PROOF).forEach(function (k) {
      var s = el('span'); s.appendChild(el('i', null, 'dot ' + PROOF[k][0]));
      s.appendChild(document.createTextNode(tally[k] + ' ' + PROOF[k][1])); t.appendChild(s);
    });
    drawLanes(flows);
    drawHops(flows);
    drawDetail(flows);
  }

  function drawLanes(flows) {
    var used = {};
    flows.forEach(function (f) {
      ends(f, 'flows_from').concat(ends(f, 'flows_to')).forEach(function (l) { used[l.id] = true; });
    });
    var lanes = {};
    Object.keys(used).forEach(function (id) {
      var lane = state.lane[id] || OUTSIDE;
      (lanes[lane] = lanes[lane] || []).push(id);
    });
    var box = $('lanes');
    clear(box);
    var hot = {};
    if (state.sel && state.nodes[state.sel] && state.nodes[state.sel].type === 'DataFlow') {
      var f = state.nodes[state.sel];
      ends(f, 'flows_from').concat(ends(f, 'flows_to')).forEach(function (l) { hot[l.id] = true; });
    }
    Object.keys(lanes).sort(function (a, b) { return a === OUTSIDE ? 1 : b === OUTSIDE ? -1 : name(a).localeCompare(name(b)); })
      .forEach(function (lane) {
        var sec = el('section', null, 'lane');
        sec.appendChild(el('h2', lane === OUTSIDE ? 'Ausserhalb' : name(lane)));
        lanes[lane].sort(function (a, b) { return name(a).localeCompare(name(b)); }).forEach(function (id) {
          var b = el('button', null, 'node' + (hot[id] || state.sel === id ? ' on' : '') +
                     (state.sel && Object.keys(hot).length && !hot[id] ? ' dim' : ''));
          b.type = 'button';
          b.appendChild(el('span', name(id)));
          b.appendChild(el('span', KIND[(state.nodes[id] || {}).type] || '', 'kind'));
          b.onclick = function () { state.sel = id; render(); };
          sec.appendChild(b);
        });
        box.appendChild(sec);
      });
  }

  function drawHops(flows) {
    var list = $('hops');
    clear(list);
    flows.forEach(function (f, i) {
      var li = el('li');
      var b = el('button', null, 'hop' + (state.sel === f.id ? ' on' : '')); b.type = 'button';
      b.appendChild(el('i', null, 'dot ' + PROOF[proof(f)][0]));
      var text = el('span');
      text.appendChild(el('span', (state.path === '@all' ? '' : (i + 1) + '. ') + (f.name || f.facts.key)));
      var from = ends(f, 'flows_from').map(function (l) { return name(l.id); }).join(', ') || '?';
      var to = ends(f, 'flows_to').map(function (l) { return name(l.id); }).join(', ') || '?';
      text.appendChild(el('span', from + ' → ' + to, 'route'));
      b.appendChild(text);
      b.onclick = function () { state.sel = f.id; render(); };
      li.appendChild(b);
      list.appendChild(li);
    });
    if (!flows.length) list.appendChild(el('li', 'Keine Abschnitte, die Sie sehen dürfen.'));
  }

  function row(dl, label, value) {
    if (value === undefined || value === null || value === '' || (Array.isArray(value) && !value.length)) return;
    dl.appendChild(el('dt', label));
    dl.appendChild(el('dd', Array.isArray(value) ? value.join(', ') : value));
  }

  function drawDetail(flows) {
    var box = $('detail');
    clear(box);
    var n = state.sel && state.nodes[state.sel];
    if (!n) {
      box.appendChild(el('h3', state.path === '@all' ? 'Überblick' : name(state.path)));
      box.appendChild(el('p', 'Wählen Sie einen Abschnitt oder einen Kasten, um zu sehen, was fliesst und was es belegt.'));
      return;
    }
    box.appendChild(el('h3', n.name || n.facts.key));
    if (n.description) box.appendChild(el('p', n.description));
    var dl = el('dl');
    if (n.type === 'DataFlow') {
      row(dl, 'Beleg', PROOF[proof(n)][1]);
      row(dl, 'Von', ends(n, 'flows_from').map(function (l) { return name(l.id); }));
      row(dl, 'Nach', ends(n, 'flows_to').map(function (l) { return name(l.id); }));
      row(dl, 'Trägt', ends(n, 'carries').map(function (l) { return l.name; }));
      row(dl, 'Eingang', ends(n, 'enters_via').map(function (l) { return l.name; }));
      row(dl, 'Belegt durch', ends(n, 'evidenced_by').map(function (l) { return l.name; }));
      ['status', 'transport', 'trigger', 'encryption', 'crosses'].forEach(function (k) { row(dl, k, n.facts[k]); });
    } else {
      row(dl, 'Art', KIND[n.type] || n.type);
      row(dl, 'Schlüssel', n.facts.key);
      row(dl, 'Umgebung', state.lane[n.id] && state.lane[n.id] !== OUTSIDE ? name(state.lane[n.id]) : 'ausserhalb');
      var touching = flows.filter(function (f) {
        return ends(f, 'flows_from').concat(ends(f, 'flows_to')).some(function (l) { return l.id === n.id; });
      });
      row(dl, 'Abschnitte', String(touching.length));
    }
    box.appendChild(dl);
  }

  window.knovas.ready(load);
})();
