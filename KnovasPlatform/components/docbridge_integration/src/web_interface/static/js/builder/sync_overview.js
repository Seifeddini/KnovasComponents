/* «Synchronisation» (SS-1220): enrol with today's token, and approve or reject a held removal.
   The server decides who may. Nothing here calls a site. */
(function () {
    var root = document.querySelector('[data-sync-overview]');
    if (!root) return;
    var csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || '';

    function post(url, body) {
        return fetch(url, {
            method: 'POST',
            headers: {'X-CSRF-Token': csrf, 'Accept': 'application/json', 'Content-Type': 'application/json'},
            body: JSON.stringify(body)
        }).then(function (response) {
            return response.json().then(function (data) {
                data = data || {};
                data.ok = response.ok;
                return data;
            });
        });
    }

    Array.prototype.forEach.call(root.querySelectorAll('[data-sync-enrol]'), function (form) {
        form.addEventListener('submit', function (event) {
            event.preventDefault();
            var box = form.parentNode.querySelector('[data-sync-token]');
            post(root.getAttribute('data-enrol-url'), {
                kind: form.getAttribute('data-enrol-kind'),
                name: form.elements.name.value,
                site: 'Plattform'
            }).then(function (data) {
                if (!data.ok) {
                    box.hidden = false;
                    box.textContent = data.error || 'Die Anmeldung ist fehlgeschlagen.';
                    return;
                }
                box.hidden = false;
                box.textContent = 'Einmal-Token, nur jetzt, 24 Stunden: ' + data.token;
            });
        });
    });

    function decide(button, approve) {
        var wrap = button.closest('[data-held-removal]');
        var reason = (wrap.querySelector('[data-held-reason]') || {}).value || '';
        post(button.getAttribute('data-held-url'), {approve: approve, reason: reason}).then(function (data) {
            if (!data.ok) {
                wrap.insertAdjacentHTML('beforeend', '<span class="b-small">' + (data.error || 'Nicht entschieden.') + '</span>');
                return;
            }
            window.location.reload();
        });
    }

    root.addEventListener('click', function (event) {
        var approve = event.target.closest('[data-held-approve]');
        var reject = event.target.closest('[data-held-reject]');
        if (approve) decide(approve, true);
        if (reject) decide(reject, false);
    });
}());
