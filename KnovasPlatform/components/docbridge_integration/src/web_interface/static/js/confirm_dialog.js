/* The Knovas confirmation (PMVP-27; the founding engineer, 2026-11-30: "ein Knovas Prompt, nicht vom Browser").
   Nothing in the Platform or the Builder asks through the browser's own confirm(); this file is the one way to ask.

   1. A dialog the page draws (templates/_parts.html, confirm_dialog): an element with data-k-confirm="<dialog id>"
      opens that <dialog> with showModal instead of following its link. The browser gives the backdrop, the focus
      trap and Escape; focus goes to «Abbrechen», and back to the element that opened it when the dialog closes.
      Without this script the element stays a link to a confirmation page of its own (GET /fragen/<id>/loeschen).
   2. KnovasConfirm.ask({title, text, confirmLabel, danger}) -> Promise<boolean>, for a script that asks at run time
      (point_cloud_mockup.js, builder/site.js, builder/sources.js, builder/component.js): it builds the same dialog,
      opens it and resolves true only when the confirm button was pressed; Escape, «Abbrechen» and a browser
      without <dialog> resolve false (nothing is done). The dialog carries the Platform's classes (k-dialog, parts.css)
      and the Builder's (b-dialog, builder.css): each page loads one of the two stylesheets and draws it in its look.

   Every text is set as text (textContent), never as mark-up. No colour is named here. */
(function () {
    'use strict';

    function focusLater(element) {
        if (element && typeof element.focus === 'function') {
            try { element.focus(); } catch (e) { /* the element is gone */ }
        }
    }

    // Open a <dialog>: focus on its «Abbrechen», back to the opener when it closes. False when it cannot be opened.
    function open(dialog, opener) {
        if (!dialog || typeof dialog.showModal !== 'function') return false;
        var back = opener || document.activeElement;
        var onClose = function () {
            dialog.removeEventListener('close', onClose);
            focusLater(back);
        };
        dialog.addEventListener('close', onClose);
        dialog.returnValue = '';
        dialog.showModal();
        focusLater(dialog.querySelector('[data-k-dialog-cancel]'));
        return true;
    }

    // 1. The dialogs a page draws: a click on data-k-confirm opens its dialog in place of the link.
    document.addEventListener('click', function (event) {
        var target = event.target;
        var opener = target && target.closest ? target.closest('[data-k-confirm]') : null;
        if (!opener) return;
        var dialog = document.getElementById(opener.getAttribute('data-k-confirm'));
        if (open(dialog, opener)) event.preventDefault();
    });

    function make(tag, classes, text) {
        var node = document.createElement(tag);
        if (classes) node.className = classes;
        if (text !== undefined && text !== null) node.textContent = String(text);
        return node;
    }

    var counter = 0;

    // 2. A question built at run time.
    function ask(options) {
        var o = options || {};
        return new Promise(function (resolve) {
            var dialog = make('dialog', 'k-dialog b-dialog');
            if (typeof dialog.showModal !== 'function') {
                resolve(false);
                return;
            }
            counter += 1;
            var id = 'k-confirm-' + counter;
            dialog.setAttribute('aria-labelledby', id + '-title');
            dialog.setAttribute('data-k-dialog', '');
            var body = make('div', 'k-dialog-body b-dialog-head');
            var inner = make('div');
            var title = make('h2', 'k-dialog-title b-h2', o.title || 'Bitte bestätigen');
            title.id = id + '-title';
            inner.appendChild(title);
            if (o.text) {
                var text = make('p', 'k-dialog-text b-muted', o.text);
                text.id = id + '-text';
                dialog.setAttribute('aria-describedby', text.id);
                inner.appendChild(text);
            }
            body.appendChild(inner);
            var foot = make('div', 'k-dialog-foot b-dialog-foot');
            var cancel = make('button', 'k-dialog-button b-button b-button--quiet', 'Abbrechen');
            cancel.type = 'button';
            cancel.setAttribute('data-k-dialog-cancel', '');
            var go = make('button', o.danger
                ? 'k-dialog-button k-dialog-button--danger b-button b-button--danger'
                : 'k-dialog-button b-button b-button--primary', o.confirmLabel || 'OK');
            go.type = 'button';
            foot.appendChild(cancel);
            foot.appendChild(go);
            dialog.appendChild(body);
            dialog.appendChild(foot);
            document.body.appendChild(dialog);

            var answer = false;
            cancel.addEventListener('click', function () { dialog.close('cancel'); });
            go.addEventListener('click', function () { answer = true; dialog.close('confirm'); });
            dialog.addEventListener('close', function () {
                if (dialog.parentNode) dialog.parentNode.removeChild(dialog);
                resolve(answer);
            });
            open(dialog, document.activeElement);
        });
    }

    window.KnovasConfirm = { ask: ask, open: open };
})();
