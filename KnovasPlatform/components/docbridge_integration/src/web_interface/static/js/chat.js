// Chat-Seite: <deep-chat> (vendor/deep-chat-2.5.1.bundle.js, MIT) gegen /api/chat.
// Deep Chat rendert im Shadow DOM; die Design-Tokens aus style.css erreichen
// es trotzdem, weil CSS-Variablen durch die Shadow-Grenze vererbt werden.

const mount = document.getElementById('chatMount');
const csrfToken = document.querySelector('meta[name="csrf-token"]').content;

const bubble = {
    padding: '10px 14px',
    borderRadius: 'var(--radius-lg)',
    maxWidth: '75%',
    lineHeight: '1.55',
};

const chat = document.createElement('deep-chat');
Object.assign(chat, {
    connect: {
        url: mount.dataset.url,
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'X-CSRF-Token': csrfToken },
    },
    introMessage: {
        text: 'Stellen Sie eine Frage oder geben Sie einen Text zum Zusammenfassen, Umformulieren oder Übersetzen ein.',
    },
    // Fehlertexte kommen von /api/chat, sind deutsch und enthalten nichts
    // vom Server ausser der Ursache.
    errorMessages: {
        displayServiceErrorMessages: true,
        overrides: { default: 'Die Antwort konnte nicht geladen werden. Bitte erneut versuchen.' },
    },
    chatStyle: {
        width: '100%',
        height: '100%',
        border: 'none',
        backgroundColor: 'var(--card-bg)',
        fontFamily: 'var(--font-body)',
        fontSize: '0.95rem',
        color: 'var(--text-primary)',
    },
    messageStyles: {
        default: {
            shared: { bubble },
            user: { bubble: { backgroundColor: 'var(--primary-color)', color: '#FFFFFF' } },
            ai: { bubble: { backgroundColor: 'var(--surface-sunken)', color: 'var(--text-primary)' } },
        },
        intro: { bubble: { ...bubble, backgroundColor: 'transparent', color: 'var(--text-secondary)' } },
        error: { bubble: { ...bubble, backgroundColor: 'var(--surface-sunken)', color: 'var(--error-color)' } },
        loading: { message: { styles: { bubble: { backgroundColor: 'var(--surface-sunken)' } } } },
    },
    inputAreaStyle: {
        borderTop: '1px solid var(--border-color)',
        backgroundColor: 'var(--card-bg)',
    },
    textInput: {
        placeholder: { text: 'Nachricht eingeben …', style: { color: 'var(--text-muted)' } },
        styles: {
            container: {
                width: 'calc(100% - 2 * var(--gutter))',
                backgroundColor: 'var(--surface-sunken)',
                border: '1px solid var(--border-color)',
                borderRadius: 'var(--radius-lg)',
                boxShadow: 'none',
            },
            text: { padding: '10px 96px 10px 12px', color: 'var(--text-primary)' },
            focus: { borderColor: 'var(--accent)' },
        },
    },
    submitButtonStyles: {
        position: 'inside-end',
        submit: {
            container: {
                default: {
                    backgroundColor: 'var(--primary-color)',
                    borderRadius: '999px',
                    padding: '6px 14px',
                    marginRight: '6px',
                },
                hover: { backgroundColor: 'var(--primary-hover)' },
            },
            text: { content: 'Senden', styles: { default: { color: '#FFFFFF', fontWeight: '600' } } },
        },
        loading: {
            container: { default: { backgroundColor: 'var(--border-color)', borderRadius: '999px', padding: '6px 14px' } },
            text: { content: 'Senden', styles: { default: { color: 'var(--text-secondary)' } } },
        },
        stop: {
            container: { default: { backgroundColor: 'var(--border-color)', borderRadius: '999px', padding: '6px 14px' } },
            text: { content: 'Stopp', styles: { default: { color: 'var(--text-primary)', fontWeight: '600' } } },
        },
        disabled: {
            container: { default: { backgroundColor: 'var(--border-color)', borderRadius: '999px', padding: '6px 14px' } },
            text: { content: 'Senden', styles: { default: { color: 'var(--text-secondary)' } } },
        },
    },
    // Deep Chat setzt den Senden-Knopf fuer ein 80 % breites Eingabefeld;
    // hier ist es bis auf den Seitenrand breit. Das Pfeil-Icon weicht dem Text.
    auxiliaryStyle: `
        #input .inside-end { inset-inline-end: calc(var(--gutter) + 6px); }
        #input .inside-end svg { display: none; }
        a { color: var(--primary-color); }
        a:not([href]) { color: inherit; text-decoration: none; cursor: text; }
        code, pre { font-family: var(--font-heading); font-size: 0.85em; }
        pre { background: var(--card-bg); border: 1px solid var(--border-color);
              border-radius: var(--radius); padding: 8px 10px; overflow-x: auto; }
        :focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
    `,
});

// Deep Chat erlaubt in Markdown jede Linkadresse, auch javascript:. Die
// Antworten stammen von einem Modell und lassen sich ueber den Gespraechs-
// inhalt beeinflussen, deshalb bleiben nur http(s)- und mailto-Links klickbar.
const SAFE_PROTOCOLS = new Set(['http:', 'https:', 'mailto:']);

function disarmLinks(root) {
    root.querySelectorAll('a[href]').forEach((link) => {
        let protocol = '';
        try {
            protocol = new URL(link.getAttribute('href'), window.location.href).protocol;
        } catch (err) {
            protocol = '';
        }
        if (SAFE_PROTOCOLS.has(protocol)) {
            link.rel = 'noopener noreferrer';
        } else {
            link.removeAttribute('href');
        }
    });
}

mount.appendChild(chat);
disarmLinks(chat.shadowRoot);
new MutationObserver(() => disarmLinks(chat.shadowRoot)).observe(chat.shadowRoot, {
    subtree: true,
    childList: true,
    attributes: true,
    attributeFilter: ['href'],
});

document.getElementById('chatReset').addEventListener('click', () => {
    chat.clearMessages(true);
    chat.focusInput();
});
