// «Dokumente»: the editor's live preview and the delete confirmation.
//
// The preview is the server's: the text goes to POST /dokumente/vorschau (X-CSRF-Token header) and the answer's
// html, made by agent_documents.render (escaped, then formatted), replaces the preview. The same function draws
// the document page, so the preview cannot differ from it. No other markup is built here.
(function () {
    'use strict';

    var meta = document.querySelector('meta[name="csrf-token"]');
    var token = meta ? meta.getAttribute('content') : '';

    var form = document.querySelector('form.adoc-editor');
    if (form) {
        var text = form.querySelector('textarea[name="text"]');
        var preview = form.querySelector('.adoc-preview');
        var address = form.getAttribute('data-preview');
        var timer = null;
        var asked = 0;

        var refresh = function () {
            var mine = ++asked;
            fetch(address, {
                method: 'POST',
                credentials: 'same-origin',
                headers: {'Content-Type': 'application/json', 'X-CSRF-Token': token},
                body: JSON.stringify({text: text.value})
            }).then(function (response) {
                return response.json();
            }).then(function (data) {
                if (mine !== asked) return;
                if (data && data.success) {
                    preview.innerHTML = data.html;
                } else {
                    preview.textContent = (data && data.error) || 'Keine Vorschau.';
                }
            }).catch(function () {
                if (mine === asked) preview.textContent = 'Keine Vorschau.';
            });
        };

        text.addEventListener('input', function () {
            clearTimeout(timer);
            timer = setTimeout(refresh, 400);
        });
        refresh();
    }

    document.querySelectorAll('form[data-confirm]').forEach(function (confirmForm) {
        confirmForm.addEventListener('submit', function (event) {
            if (!window.confirm(confirmForm.getAttribute('data-confirm'))) event.preventDefault();
        });
    });
})();
