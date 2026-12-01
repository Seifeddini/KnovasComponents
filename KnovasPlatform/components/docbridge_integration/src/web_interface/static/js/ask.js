/* Knovas Assistent (PMVP-22a, PMVP-23, PMVP-24, PMVP-27): the box of the start page and of a chat, and the references
   on the ask page.

   The box (ask.html, ask_box: form.ask-again): the field grows with its text up to a few lines (ask.css caps it);
   Enter sends the form, Shift+Enter breaks the line (while an input method composes, Enter is left to it). Without
   this script the button sends.

   The model picker (ask.html, .ask-picker): this script shows the Knovas picker and hides the <select>, which stays
   the form's control (it sends the model). The button opens the list above it; a click or Enter/Space on an option
   chooses it, the arrows, Home and End move, Escape and a click elsewhere close it. Choosing sets the <select>'s
   value and the button's text (textContent). Without this script the <select> is the picker.

   The ask page (ask.html): without this script every quote stands open under its statement. Here each closes,
   and its reference (a button with aria-controls) opens and closes its own quote, in place.

   Deleting a chat asks in the Knovas dialog (static/js/confirm_dialog.js, PMVP-27), never in the browser's own.

   The waiting line (PMVP-24), for every box: when a question is sent, the button is disabled, the box keeps the
   question and the status line under it says the first text; after data-wait-slow-ms (20 s) the second; after
   data-wait-giveup-ms (170 s, past the server's deadline of 150 s) the third, and the button works again. A second
   Enter or click while waiting sends nothing. On pageshow (back and forward) the box is reset. The line's texts are
   the three fixed ones below, set as text; nothing else is written.

   The skeleton (ask.html's .ask-pending before each box): while the question is on its way it shows the question
   (set as text) and grey bars where the answer will stand; on the start page the title steps aside and the page
   stands at the top, as the chat page it leads to. Given up, or back on the page (pageshow), it is hidden again.

   «Direkt» (PMVP-28, O-13): with the box's way (radios answer_mode) at «Direkt», the waiting line's first text is
   WAIT_DIRECT and the skeleton draws no source chips; the later texts are the same. The switch itself is two
   radios that ask.css draws as a segmented pill; it needs no script.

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
    var WAIT_DIRECT = 'Der Knovas Assistent fragt das Sprachmodell \u2026';
    var SLOW_MS = 20000;
    var GIVE_UP_MS = 170000;

    // The waiting of one box: its status line is inside the form or right after it (ask.html).
    var waiting = function (form, button, shown) {
        shown = shown || { start: function () {}, stop: function () {}, direct: function () { return false; } };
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
            if (step === 1 && shown.direct()) line.textContent = WAIT_DIRECT;
            else line.textContent = WAIT_TEXTS[step];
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
            shown.stop();
        };
        window.addEventListener('pageshow', reset);
        return {
            sending: function () { return sending; },
            start: function () {
                stop();
                sending = true;
                if (button) button.disabled = true;
                say(1);
                shown.start();
                timers.push(setTimeout(function () { say(2); }, after('data-wait-slow-ms', SLOW_MS)));
                timers.push(setTimeout(function () {
                    say(3);
                    sending = false;
                    if (button) button.disabled = false;
                    shown.stop();
                }, after('data-wait-giveup-ms', GIVE_UP_MS)));
            }
        };
    };

    // --- the boxes: the start page's new question, a chat's follow-up ---------------------------------------
    Array.prototype.forEach.call(document.querySelectorAll('form.ask-again'), function (again) {
        var button = again.querySelector('button[type="submit"]');
        var pending = again.previousElementSibling;
        if (!pending || !pending.hasAttribute('data-ask-pending')) pending = null;
        var main = again.closest('main');
        var startPage = !!(main && main.classList.contains('ask-start'));
        var title = startPage ? main.querySelector('.ask-start-title') : null;
        var asked = pending && pending.querySelector('[data-ask-pending-question]');
        var sourceChips = pending && pending.querySelector('[data-ask-pending-sources]');
        if (asked) asked.classList.add(startPage ? 'k-title' : 'ask-turn-question');
        // «Direkt» chosen in this box (PMVP-28): no sources will come, so the skeleton draws none.
        var direct = function () {
            var way = again.querySelector('input[name="answer_mode"]:checked');
            return !!(way && way.value === 'direct');
        };
        var skeleton = {
            direct: direct,
            start: function () {
                if (!pending) return;
                var text = again.querySelector('textarea[name="question"]');
                if (asked && text) asked.textContent = text.value.trim();
                if (sourceChips) sourceChips.hidden = direct();
                if (startPage) {
                    main.classList.remove('ask-start');
                    main.classList.add('ask-start-sent');
                    if (title) title.hidden = true;
                }
                pending.hidden = false;
            },
            stop: function () {
                if (!pending) return;
                pending.hidden = true;
                if (startPage) {
                    main.classList.add('ask-start');
                    main.classList.remove('ask-start-sent');
                    if (title) title.hidden = false;
                }
            }
        };
        var againWait = waiting(again, button, skeleton);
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

    // --- the model picker ---------------------------------------------------------------------------------
    Array.prototype.forEach.call(document.querySelectorAll('[data-ask-picker]'), function (picker) {
        var form = picker.closest('form');
        var select = form && form.querySelector('select[name="model"]');
        var button = picker.querySelector('.ask-picker-button');
        var list = picker.querySelector('[role="listbox"]');
        var label = picker.querySelector('[data-ask-picker-label]');
        if (!select || !button || !list || !label) return;
        var options = Array.prototype.slice.call(list.querySelectorAll('[role="option"]'));
        var active = -1;

        var chosenIndex = function () {
            for (var i = 0; i < options.length; i++) {
                if (options[i].getAttribute('data-value') === select.value) return i;
            }
            return 0;
        };
        var activate = function (index) {
            active = Math.max(0, Math.min(options.length - 1, index));
            options.forEach(function (option, i) { option.classList.toggle('is-active', i === active); });
            list.setAttribute('aria-activedescendant', options[active].id);
        };
        var close = function (focusButton) {
            list.hidden = true;
            button.setAttribute('aria-expanded', 'false');
            if (focusButton) button.focus();
        };
        var open = function () {
            list.hidden = false;
            button.setAttribute('aria-expanded', 'true');
            activate(chosenIndex());
            list.focus();
        };
        var show = function (index) {
            var option = options[index];
            if (!option) return;
            select.value = option.getAttribute('data-value');
            options.forEach(function (o) { o.setAttribute('aria-selected', o === option ? 'true' : 'false'); });
            label.textContent = option.textContent.trim();
        };
        var choose = function (index) {
            show(index);
            close(true);
        };

        // the Knovas picker in place of the browser's
        picker.hidden = false;
        select.hidden = true;
        var selectLabel = form.querySelector('label[for="' + select.id + '"]');
        if (selectLabel) selectLabel.hidden = true;
        show(chosenIndex());

        button.addEventListener('click', function () {
            if (list.hidden) open(); else close(true);
        });
        button.addEventListener('keydown', function (event) {
            if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
                event.preventDefault();
                open();
            }
        });
        options.forEach(function (option, i) {
            option.addEventListener('mousemove', function () { if (active !== i) activate(i); });
            option.addEventListener('click', function () { choose(i); });
        });
        list.addEventListener('keydown', function (event) {
            var key = event.key;
            if (key === 'ArrowDown') activate(active + 1);
            else if (key === 'ArrowUp') activate(active - 1);
            else if (key === 'Home') activate(0);
            else if (key === 'End') activate(options.length - 1);
            else if (key === 'Enter' || key === ' ') choose(active);
            else if (key === 'Escape') close(true);
            else if (key === 'Tab') { close(false); return; }
            else return;
            event.preventDefault();
        });
        document.addEventListener('click', function (event) {
            if (!list.hidden && !picker.contains(event.target)) close(false);
        });
        window.addEventListener('pageshow', function () { show(chosenIndex()); });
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
