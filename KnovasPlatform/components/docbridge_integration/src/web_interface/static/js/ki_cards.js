/* Cards of protocol v1 (SS-1243 E12 S8; moved here for SS-1242 E11 C10 so «KI-Threads» and «KI-Chat» draw them alike).
 *
 * KnovasCards.render(card, box, send): draws `card` into `box`; `send(extra)` posts the answer (question_id added by
 * the caller). Kinds: choice, form, confirm_write, widget_preview, budget, text; `message` (the chat's «Du bist dran»)
 * draws nothing: the chat's composer answers it. Every text from the service is set with textContent, never as HTML.
 * E15 (SS-1599) extends confirm_write here, not in the pages' scripts. E16 (SS-1612) adds page_review: the page a
 * thread built, opened as a preview under «Eigene Ansichten» (`ctx.threadId` names the thread), saved or sent back.
 * SS-1769: `ctx.reason` is why a process's run waits, in the page's words for the card's code.
 */
(function () {
    'use strict';
    function el(tag, text, cls) {
        var e = document.createElement(tag);
        if (text !== undefined && text !== null) e.textContent = String(text);
        if (cls) e.className = cls;
        return e;
    }
    function hex(id) { return String(id || '').replace(/-/g, '').toLowerCase(); }
    function render(q, box, send, ctx) {
        if (q.question) { var p = el('p', q.question, 'ki-card-question'); p.setAttribute('dir', 'auto'); box.appendChild(p); }
        if (ctx && ctx.reason) box.appendChild(el('p', 'Grund: ' + ctx.reason + '.', 'ki-card-note'));
        var kind = q.kind;
        if (kind === 'message') {
            box.appendChild(el('p', 'Du bist dran: schreiben Sie dem Thread im KI-Chat.', 'k-muted'));
        } else if (kind === 'choice') {
            // Options as quiet rows, numbered, plus one row for an own answer (the service takes {answer} for any kind).
            var list = el('div', null, 'ki-choices');
            (q.options || []).forEach(function (label, i) {
                var b = el('button', null, 'ki-option ki-choice'); b.type = 'button';
                b.appendChild(el('span', String(i + 1), 'ki-choice-n'));
                b.appendChild(el('span', label, 'ki-choice-label'));
                if (q.recommended === i) b.appendChild(el('span', 'empfohlen', 'ki-choice-tag'));
                b.addEventListener('click', function () { send({ option: i }); });
                list.appendChild(b);
            });
            var own = el('form', null, 'ki-choice ki-choice-own');
            own.appendChild(el('span', String((q.options || []).length + 1), 'ki-choice-n'));
            var inp0 = el('input'); inp0.type = 'text'; inp0.maxLength = 4000; inp0.placeholder = 'Etwas anderes …';
            inp0.setAttribute('aria-label', 'Eigene Antwort');
            var go0 = el('button', '↑', 'ki-choice-send'); go0.type = 'submit'; go0.setAttribute('aria-label', 'Senden');
            own.appendChild(inp0); own.appendChild(go0);
            own.addEventListener('submit', function (ev) { ev.preventDefault(); if (inp0.value.trim()) send({ answer: inp0.value.trim() }); });
            list.appendChild(own);
            box.appendChild(list);
        } else if (kind === 'form') {
            var form = el('form', null, 'ki-form');
            (q.fields || []).forEach(function (f) {
                var id = 'ki-f-' + f.name;
                var label = el('label', f.label + (f.required ? ' *' : '')); label.htmlFor = id;
                var input;
                if (f.type === 'select') {
                    input = el('select');
                    (f.options || []).forEach(function (o) { var opt = el('option', o); opt.value = o; input.appendChild(opt); });
                } else {
                    input = el('input');
                    input.type = f.type === 'number' ? 'number' : (f.type === 'date' ? 'date' : 'text');
                    if (f.type === 'number') input.step = 'any';
                }
                input.id = id; input.name = f.name; input.required = !!f.required;
                form.appendChild(label); form.appendChild(input);
            });
            var sub = el('button', 'Senden'); sub.type = 'submit'; form.appendChild(sub);
            form.addEventListener('submit', function (ev) {
                ev.preventDefault();
                var values = {};
                (q.fields || []).forEach(function (f) { var v = form.elements[f.name].value; if (v !== '') values[f.name] = v; });
                send({ form: values });
            });
            box.appendChild(form);
        } else if (kind === 'confirm_write') {
            if (q.summary) { var s = el('p', q.summary); s.setAttribute('dir', 'auto'); box.appendChild(s); }
            var table = el('table', null, 'ki-changes');
            var head = el('tr');
            ['Änderung', 'Knoten', 'Was'].forEach(function (h) { head.appendChild(el('th', h)); });
            table.appendChild(head);
            var OPS = { create_node: 'neu', update_node: 'ändern', set_fact: 'Angabe', remove_fact: 'Angabe entfernen',
                        link: 'verknüpfen', unlink: 'lösen', retire_node: 'stilllegen',
                        create_type: 'neuer Typ (Ontologie)', update_type: 'Typ ändern (Ontologie)',
                        add_attribute: 'neues Feld (Ontologie)', update_attribute: 'Feld ändern (Ontologie)',
                        retire_attribute: 'Feld stilllegen (Ontologie)', create_relation: 'neue Beziehung (Ontologie)',
                        update_relation: 'Beziehung ändern (Ontologie)' };
            (q.changes || []).forEach(function (c) {
                var tr = el('tr');
                tr.appendChild(el('td', OPS[c.op] || c.op));
                tr.appendChild(el('td', c.key || c.type || c.relation));
                var what = [c.key ? c.type : null, c.parent && ('unter ' + c.parent),
                            (c.display_de || c.display_en) && [c.display_de, c.display_en].filter(Boolean).join(' / '),
                            c.name, c.description,
                            c.from_types && (c.from_types.join(', ') + ' → ' + (c.to_types || []).join(', ')),
                            c.inverse && ('umgekehrt: ' + c.inverse),
                            c.enum_values && ('Werte: ' + c.enum_values.join(', ')),
                            c.fact && (c.fact + (c.value !== undefined ? ' = ' + c.value : (c.datatype ? ' (' + c.datatype + ')' : ''))),
                            c.relation && c.target && (c.relation + ' → ' + c.target)]
                    .filter(Boolean).join(' · ');
                var td = el('td', what); td.setAttribute('dir', 'auto'); tr.appendChild(td);
                table.appendChild(tr);
            });
            box.appendChild(table);
            var note = el('p', 'Übernehmen schreibt diese Änderungen mit Ihren Rechten in den Brain, alle oder keine.', 'ki-card-note');
            box.appendChild(note);
            var yes = el('button', 'Übernehmen', 'ki-option'); yes.type = 'button';
            yes.addEventListener('click', function () { send({ confirm: true, digest: q.digest }); });
            var no = el('button', 'Ablehnen', 'ki-option'); no.type = 'button';
            no.addEventListener('click', function () { send({ confirm: false }); });
            box.appendChild(yes); box.appendChild(no);
        } else if (kind === 'page_review') {
            if (q.title) { var t = el('p', q.title, 'ki-card-title'); t.setAttribute('dir', 'auto'); box.appendChild(t); }
            if (q.summary) { var ps = el('p', q.summary); ps.setAttribute('dir', 'auto'); box.appendChild(ps); }
            var reads = q.reads || {};
            var names = Object.keys(reads);
            if (names.length) {
                var ul = el('ul', null, 'ki-page-reads');
                box.appendChild(el('p', 'Die Seite liest (mit den Rechten der Person, die sie ansieht):', 'k-muted'));
                names.forEach(function (n) { ul.appendChild(el('li', n + ': ' + (reads[n] || []).join(', '))); });
                box.appendChild(ul);
            }
            var tid = hex(ctx && ctx.threadId);
            if (/^[0-9a-f]{32}$/.test(tid) && /^[0-9a-f]{64}$/.test(String(q.page || ''))) {
                var a = el('a', 'Vorschau öffnen', 'ki-option');
                a.href = '/custom-views/draft-' + tid + '-' + q.page;
                a.target = '_blank'; a.rel = 'noopener';
                box.appendChild(a);
            }
            box.appendChild(el('p', 'Speichern legt genau diese Fassung unter «Seiten» ab. Nur Sie sehen sie, bis ein Administrator eine Freigabe erteilt.', 'ki-card-note'));
            var save = el('button', 'Speichern', 'ki-option'); save.type = 'button';
            save.addEventListener('click', function () { send({ save: true, digest: q.page }); });
            box.appendChild(save);
            var fc = el('form'); var tc = el('textarea'); tc.rows = 2; tc.maxLength = 4000; tc.required = true;
            tc.setAttribute('aria-label', 'Was soll sich ändern?'); tc.placeholder = 'Was soll sich ändern?';
            var gc = el('button', 'Änderungen wünschen'); gc.type = 'submit';
            fc.appendChild(tc); fc.appendChild(gc);
            fc.addEventListener('submit', function (ev) { ev.preventDefault(); send({ save: false, answer: tc.value }); });
            box.appendChild(fc);
        } else if (kind === 'widget_preview') {
            box.appendChild(el('p', 'Widget ' + (q.widget || '') + ' · Stand ' + (q.commit || ''), 'k-muted'));
            [['Passt', 'ok'], ['Bitte ändern', 'ändern']].forEach(function (pair) {
                var b = el('button', pair[0], 'ki-option'); b.type = 'button';
                b.addEventListener('click', function () { send({ answer: pair[1] }); });
                box.appendChild(b);
            });
        } else if (kind === 'budget') {
            box.appendChild(el('p', 'Der Thread braucht mehr Budget (noch CHF ' + Number(q.needed_chf || 0).toFixed(2) + ').'));
            var f2 = el('form'); var inp = el('input'); inp.type = 'number'; inp.min = '1'; inp.step = '1'; inp.required = true;
            inp.setAttribute('aria-label', 'Neues Budget in CHF');
            var go = el('button', 'Budget erhöhen'); go.type = 'submit';
            f2.appendChild(inp); f2.appendChild(go);
            f2.addEventListener('submit', function (ev) { ev.preventDefault(); send({ budget_chf: Number(inp.value) }); });
            box.appendChild(f2);
        } else {
            var f3 = el('form'); var ta = el('textarea'); ta.rows = 3; ta.maxLength = 4000; ta.required = true;
            ta.setAttribute('aria-label', 'Ihre Antwort');
            var go3 = el('button', 'Antworten'); go3.type = 'submit';
            f3.appendChild(ta); f3.appendChild(go3);
            f3.addEventListener('submit', function (ev) { ev.preventDefault(); send({ answer: ta.value }); });
            box.appendChild(f3);
        }
    }
    window.KnovasCards = { render: render, el: el };
})();
