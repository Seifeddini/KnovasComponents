/* Knovas Assistent (PMVP-22a, PMVP-23, PMVP-24, PMVP-27): the box of the start page and of a chat, and the references
   on the ask page.

   The box (ask.html, ask_box: form.ask-again): the field grows with its text up to a few lines (ask.css caps it);
   Enter sends the form, Shift+Enter breaks the line (while an input method composes, Enter is left to it). Without
   this script the button sends. The model picker is a plain <select> and needs nothing here.

   The ask page (ask.html): without this script every quote stands open under its statement. Here each closes,
   and its reference (a button with aria-controls) opens and closes its own quote, in place.

   Deleting a chat asks in the Knovas dialog (static/js/confirm_dialog.js, PMVP-27), never in the browser's own.

   The waiting line (PMVP-24), for every box: when a question is sent, the button is disabled, the box keeps the
   question and the status line under it says the first text; after data-wait-slow-ms (20 s) the second; after
   data-wait-giveup-ms (170 s, past the server's deadline of 150 s) the third, and the button works again. A second
   Enter or click while waiting sends nothing. On pageshow (back and forward) the box is reset. The line's texts are
   the three fixed ones below, set as text; nothing else is written.

   No markup is written from text: only attributes, classes, styles and the hidden property change. */
(function () {
    'use strict';

    // --- the waiting line ----------------------------------------------------------------------------------
    var WAIT_TEXTS = [
        '',
        'Der Knovas Assistent sucht in Ihren Quellen und pr\u00fcft die Antwort \u2026',
        'Das dauert l\u00e4nger als sonst. Die Antwort kommt, sobald sie gepr\u00fcft ist.',
        'Keine Antwort erhalten. Bitte versuchen Sie es noch einmal.'
    ];
    var SLOW_MS = 20000;
    var GIVE_UP_MS = 170000;

    // The waiting of one box: its status line is inside the form or right after it (ask.html).
    var waiting = function (form, button) {
        var line = form.querySelector('.ask-wait');
        var next = form.nextElementSibling;
        if (!line && next && next.classList.contains('ask-wait')) line = next;
        var timers = [];
        var sending = false;
        var after = function (name, fallback) {
            var ms = line ? parseInt(line.getAttribute(name), 10) : NaN;
            return ms > 0 ? ms : fallback;
        };
        var say = function (step) {
            if (!line) return;
            line.textContent = WAIT_TEXTS[step];
            line.setAttribute('data-wait-step', String(step));
        };
        var stop = function () {
            timers.forEach(clearTimeout);
            timers = [];
        };
        var reset = function () {
            stop();
            sending = false;
            if (button) button.disabled = false;
            say(0);
        };
        window.addEventListener('pageshow', reset);
        return {
            sending: function () { return sending; },
            start: function () {
                stop();
                sending = true;
                if (button) button.disabled = true;
                say(1);
                timers.push(setTimeout(function () { say(2); }, after('data-wait-slow-ms', SLOW_MS)));
                timers.push(setTimeout(function () {
                    say(3);
                    sending = false;
                    if (button) button.disabled = false;
                }, after('data-wait-giveup-ms', GIVE_UP_MS)));
            }
        };
    };

    // --- the boxes: the start page's new question, a chat's follow-up ---------------------------------------
    Array.prototype.forEach.call(document.querySelectorAll('form.ask-again'), function (again) {
        var button = again.querySelector('button[type="submit"]');
        var againWait = waiting(again, button);
        again.addEventListener('submit', function (event) {
            if (againWait.sending()) {
                event.preventDefault();
                return;
            }
            againWait.start();
        });
        var field = again.querySelector('textarea[name="question"]');
        if (!field) return;
        // The field grows with its text; ask.css's max-height caps it and it scrolls beyond.
        var grow = function () {
            field.style.height = 'auto';
            field.style.height = field.scrollHeight + 'px';
        };
        field.addEventListener('input', grow);
        window.addEventListener('pageshow', grow);
        grow();
        field.addEventListener('keydown', function (event) {
            if (event.key !== 'Enter' || event.shiftKey || event.isComposing) return;
            event.preventDefault();
            if (!field.value.trim() || againWait.sending()) return;
            if (typeof again.requestSubmit === 'function') again.requestSubmit(button || undefined);
            else if (button) button.click();
        });
    });

    // --- the references on the ask page --------------------------------------------------------------------
    var chips = document.querySelectorAll('.ask-statement [aria-controls]');
    Array.prototype.forEach.call(chips, function (chip) {
        var quote = document.getElementById(chip.getAttribute('aria-controls'));
        if (!quote) return;
        var set = function (open) {
            quote.hidden = !open;
            chip.setAttribute('aria-expanded', open ? 'true' : 'false');
            chip.classList.toggle('k-ref--on', open);
        };
        set(false);
        chip.addEventListener('click', function () {
            set(quote.hidden);
        });
    });
})();
