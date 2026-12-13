/* «Seiten» (SS-1612 E16 S4): the library of pages built in the AI center.
 *
 * Lists the person's pages and those shared with them (GET /api/pages); for their own: versions and roll back,
 * ask to share with some of their roles, take a share back, retire, record in the Brain again. An administrator
 * also sees the open share requests, previews exactly the requested version and approves or declines it. Every
 * text from the server is set with textContent, never as markup.
 */
(function () {
    'use strict';
    var STATUS = { saved: 'gespeichert', shared: 'geteilt', retired: 'stillgelegt' };

    function el(tag, text, cls) {
        var e = document.createElement(tag);
        if (text !== undefined && text !== null) e.textContent = String(text);
        if (cls) e.className = cls;
        return e;
    }
    function csrf() {
        var m = document.querySelector('meta[name="csrf-token"]');
        return m ? m.getAttribute('content') || '' : '';
    }
    function call(method, url, body) {
        var init = { method: method, credentials: 'same-origin', cache: 'no-store',
                     headers: { 'Accept': 'application/json', 'X-CSRF-Token': csrf() } };
        if (body !== undefined) { init.headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(body); }
        return fetch(url, init).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (data) { return { status: r.status, data: data || {} }; });
        }, function () { return { status: 0, data: { error: 'Keine Verbindung zur Plattform.' } }; });
    }
    function say(text) {
        var box = document.getElementById('pgMessage');
        box.textContent = text || '';
        box.hidden = !text;
    }
    function myRoles() {
        var t = document.getElementById('pgRoles');
        return t ? Array.prototype.map.call(t.content.querySelectorAll('[data-role]'), function (n) { return n.getAttribute('data-role'); }) : [];
    }
    function pageUrl(p, action) { return '/api/pages/' + encodeURIComponent(p.id) + '/' + action; }
    function after(r) {
        if (r.status >= 200 && r.status < 300) {
            var b = r.data.brain;
            say(b && b.status !== 'applied' ? 'Gespeichert. Der Eintrag im Brain ist nicht gelungen (' + (b.reason || 'Fehler') + '); «Im Brain eintragen» versucht es nochmals.' : '');
            load();
        } else {
            say(r.data.error || 'Das ging nicht.');
        }
    }
    function button(label, onClick) {
        var b = el('button', label, 'ki-option'); b.type = 'button';
        b.addEventListener('click', onClick);
        return b;
    }

    function versions(p, box) {
        box.textContent = 'Versionen werden geladen …';
        call('GET', pageUrl(p, 'versions')).then(function (r) {
            box.textContent = '';
            if (r.status !== 200) { box.textContent = r.data.error || 'Nicht lesbar.'; return; }
            var ul = el('ul', null, 'cv-invalid-list');
            (r.data.versions || []).forEach(function (v) {
                var li = el('li');
                li.appendChild(el('span', 'Version ' + v.version + ' · ' + (v.saved_at || '').slice(0, 16).replace('T', ' ') + ' · ' + v.coded_by + ' · ', null));
                li.appendChild(el('span', v.digest.slice(0, 12), 'cv-mono'));
                if (v.version === p.current_version) li.appendChild(el('span', ' (aktuell)'));
                else if (p.mine && p.status !== 'retired') {
                    li.appendChild(button('Zurück auf diese Version', function () {
                        call('POST', pageUrl(p, 'rollback'), { version: v.version }).then(after);
                    }));
                }
                ul.appendChild(li);
            });
            box.appendChild(ul);
        });
    }

    function shareForm(p) {
        var form = el('form', null, 'ki-form');
        var roles = myRoles();
        if (!roles.length) { form.appendChild(el('p', 'Sie haben keine Rolle, mit der Sie teilen könnten.', 'cv-hint')); return form; }
        form.appendChild(el('p', 'Teilen mit (ein Administrator gibt die aktuelle Fassung frei):', 'cv-hint'));
        roles.forEach(function (role) {
            var label = el('label'); var box = el('input'); box.type = 'checkbox'; box.value = role;
            label.appendChild(box); label.appendChild(document.createTextNode(' ' + role));
            form.appendChild(label);
        });
        var go = el('button', 'Freigabe beantragen'); go.type = 'submit'; form.appendChild(go);
        form.addEventListener('submit', function (ev) {
            ev.preventDefault();
            var picked = Array.prototype.filter.call(form.querySelectorAll('input[type=checkbox]'), function (c) { return c.checked; })
                .map(function (c) { return c.value; });
            call('POST', pageUrl(p, 'share'), { roles: picked }).then(after);
        });
        return form;
    }

    function card(p) {
        var item = el('article', null, 'cv-admin');
        var head = el('h3', p.title, 'cv-admin-heading'); head.setAttribute('dir', 'auto');
        item.appendChild(head);
        var facts = [STATUS[p.status] || p.status, 'Version ' + (p.sees_version || p.current_version)];
        if (p.shared_version) facts.push('geteilt: Version ' + p.shared_version + ' mit ' + p.shared_roles.join(', '));
        if (p.share_request_version) facts.push('Freigabe beantragt: Version ' + p.share_request_version + ' für ' + p.share_request_roles.join(', '));
        if (!p.mine) facts.push('mit Ihnen geteilt');
        if (p.mine) facts.push(p.brain_written ? 'im Brain eingetragen (' + p.brain_key + ')' : 'im Brain nicht eingetragen');
        item.appendChild(el('p', facts.join(' · '), 'cv-hint'));
        var open = el('a', 'Öffnen', 'ki-option'); open.href = '/custom-views/' + encodeURIComponent(p.view_id);
        item.appendChild(open);
        if (p.mine && p.status !== 'retired') {
            var vbox = el('div');
            item.appendChild(button('Versionen', function () { versions(p, vbox); }));
            if (!p.brain_written) item.appendChild(button('Im Brain eintragen', function () { call('POST', pageUrl(p, 'record'), {}).then(after); }));
            if (p.shared_version) item.appendChild(button('Freigabe zurücknehmen', function () { call('POST', pageUrl(p, 'unshare'), {}).then(after); }));
            item.appendChild(button('Stilllegen', function () {
                if (window.confirm('Seite stilllegen? Niemand sieht sie danach mehr; ihre Versionen bleiben erhalten.')) {
                    call('POST', pageUrl(p, 'retire'), {}).then(after);
                }
            }));
            item.appendChild(shareForm(p));
            item.appendChild(vbox);
        }
        return item;
    }

    function request(p) {
        var item = el('article', null, 'cv-admin');
        var head = el('h3', p.title, 'cv-admin-heading'); head.setAttribute('dir', 'auto');
        item.appendChild(head);
        item.appendChild(el('p', 'Version ' + p.share_request_version + ' für ' + p.share_request_roles.join(', '), 'cv-hint'));
        var look = el('a', 'Ansehen', 'ki-option'); look.href = '/custom-views/' + encodeURIComponent(p.view_id); look.target = '_blank'; look.rel = 'noopener';
        item.appendChild(look);
        item.appendChild(button('Freigeben', function () { call('POST', pageUrl(p, 'decide'), { approve: true, version: p.share_request_version, roles: p.share_request_roles }).then(after); }));
        item.appendChild(button('Ablehnen', function () { call('POST', pageUrl(p, 'decide'), { approve: false, version: p.share_request_version }).then(after); }));
        return item;
    }

    function load() {
        call('GET', '/api/pages').then(function (r) {
            var list = document.getElementById('pgList');
            list.textContent = '';
            if (r.status !== 200) { list.appendChild(el('p', r.data.error || 'Die Seiten sind gerade nicht lesbar.', 'cv-hint')); return; }
            var pages = r.data.pages || [];
            if (!pages.length) list.appendChild(el('p', 'Noch keine Seiten. Bitten Sie im KI-Chat einen Thread, Ihnen eine Seite zu bauen.', 'cv-hint'));
            pages.forEach(function (p) { list.appendChild(card(p)); });
            var req = document.getElementById('pgRequests');
            if (req) {
                req.textContent = '';
                var open = r.data.requests || [];
                if (!open.length) req.appendChild(el('p', 'Keine offenen Freigaben.', 'cv-hint'));
                open.forEach(function (p) { req.appendChild(request(p)); });
            }
        });
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', load);
    else load();
})();
