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

const SEND_ICON = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="#FFFFFF" stroke-width="2" '
    + 'stroke-linecap="round" stroke-linejoin="round"><path d="M14.5 21.7a.5.5 0 0 0 .9 0l6.5-19'
    + 'a.5.5 0 0 0-.6-.6l-19 6.5a.5.5 0 0 0 0 .9l7.9 3.2a2 2 0 0 1 1.1 1.1z"/><path d="m21.9 2.1-11 11"/></svg>';

function sendButton(look, hover) {
    return {
        container: { default: look, ...(hover ? { hover } : {}) },
        svg: { content: SEND_ICON },
        text: { content: 'Senden' },
    };
}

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
                backgroundColor: 'var(--surface-sunken)',
                border: '1px solid var(--border-color)',
                borderRadius: 'var(--radius)',
                boxShadow: 'none',
            },
            text: { padding: '13px 16px', fontSize: '1rem', color: 'var(--text-primary)' },
            focus: { borderColor: 'var(--accent)', backgroundColor: 'var(--card-bg)' },
        },
    },
    // Wie der Suchen-Knopf (.btn.btn-primary): Pille, Icon und Text, gesperrt
    // mit 65 % Deckkraft statt grau.
    submitButtonStyles: {
        position: 'inside-end',
        submit: sendButton({ backgroundColor: 'var(--primary-color)', opacity: '1', cursor: 'pointer' },
            { backgroundColor: 'var(--primary-hover)' }),
        loading: sendButton({ backgroundColor: 'var(--primary-color)', opacity: '0.65', cursor: 'progress' }),
        disabled: sendButton({ backgroundColor: 'var(--primary-color)', opacity: '0.65', cursor: 'not-allowed' }),
    },
    // Deep Chat legt den Knopf absolut ins Eingabefeld. Hier steht er wie in
    // der Suche daneben: im Fluss der Eingabezeile, Feld und Knopf zentriert.
    auxiliaryStyle: `
        #input { box-sizing: border-box; justify-content: flex-start; align-items: center;
                 gap: 10px; padding: 12px var(--gutter); }
        #input .input-button-container:empty { display: none; }
        #text-input-container { flex: 1; width: auto !important; margin: 0 !important; }
        #input .inside-end { position: static; display: inline-flex; align-items: center; gap: 6px;
                             height: auto; margin: 0; padding: 13px 22px; border-radius: 999px;
                             transition: background 0.2s; }
        #input .inside-end svg { width: 16px; height: 16px; padding: 0; filter: none !important; }
        #input .inside-end svg path { stroke: #FFFFFF !important; stroke-width: 2 !important; fill: none !important; }
        #input .inside-end .text-button { height: auto; margin: 0; font-size: 0.95rem; font-weight: 600;
                                          color: #FFFFFF !important; }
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

// Modellwahl: die Liste kommt von Knovas ueber /api/chat/models. Mit
// weniger als zwei Modellen bleibt das Feld verborgen, und /api/chat bekommt
// kein "model" -- Knovas nimmt dann sein Standardmodell.
const modelField = document.getElementById('chatModelField');
const modelSelect = document.getElementById('chatModel');

async function loadModels() {
    let models = [];
    try {
        const response = await fetch(modelSelect.dataset.url, { credentials: 'same-origin' });
        if (response.ok) models = (await response.json()).models || [];
    } catch (err) {
        models = [];
    }
    if (models.length < 2) return;
    for (const model of models) {
        const option = new Option(model.name, model.id, model.default, model.default);
        if (model.description) option.title = model.description;
        modelSelect.add(option);
    }
    modelField.hidden = false;
}

chat.requestInterceptor = (details) => {
    if (!modelField.hidden && modelSelect.value) details.body.model = modelSelect.value;
    return details;
};

loadModels();

document.getElementById('chatReset').addEventListener('click', () => {
    chat.clearMessages(true);
    chat.focusInput();
});
