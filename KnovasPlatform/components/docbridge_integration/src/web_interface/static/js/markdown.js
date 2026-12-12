// Kleiner Markdown-Renderer fuer die Dokumentvorschau, den KI-Chat und die Artefakte.
//
// SICHERHEIT: Der Eingabetext stammt aus fremden Dokumenten oder von einem Sprachmodell. knovas_extract
// entfernt serverseitig Markup, escaped aber keinen Textinhalt -- ein DOCX mit dem woertlichen Text
// "<script>" liefert genau diese Zeichen zurueck. Deshalb wird hier IMMER zuerst escaped und erst danach
// formatiert. Diese Reihenfolge umzudrehen oeffnet XSS. Links nur mit http(s) oder mailto.
//
// Kann: Ueberschriften, Absaetze, Listen (- * 1.), Aufgabenlisten ([ ] [x]), Tabellen (GFM, mit
// Ausrichtung), Codebloecke (```), Zitate (>), Trennlinien (---), **fett**, *kursiv*, ~~durch~~, `code`, Links.
(function () {
    'use strict';

    var ALLOWED_LINK_SCHEMES = /^(https?:|mailto:)/i;
    var LINK_PATTERN = /\[([^\]]+)\]\(((?:[^()\s]|\([^()\s]*\))*)\)/g;

    function escapeHtml(text) {
        return String(text)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    /** Inline-Auszeichnung auf bereits escaptem Text. Code-Spans werden zuerst beiseitegelegt. */
    function renderInline(escaped) {
        var codes = [];
        var text = escaped.replace(/`([^`]+)`/g, function (m, code) {
            codes.push(code);
            return '\u0000' + (codes.length - 1) + '\u0000';
        });
        text = text
            .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
            .replace(/__([^_]+)__/g, '<strong>$1</strong>')
            .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, '$1<em>$2</em>')
            .replace(/~~([^~]+)~~/g, '<del>$1</del>')
            .replace(LINK_PATTERN, function (match, label, href) {
                // Zweite Verteidigungslinie: der Server filtert Schemata bereits.
                if (!ALLOWED_LINK_SCHEMES.test(href)) {
                    return label;
                }
                return '<a href="' + href + '" target="_blank" rel="noopener noreferrer">' + label + '</a>';
            });
        return text.replace(/\u0000(\d+)\u0000/g, function (m, i) {
            return '<code>' + codes[Number(i)] + '</code>';
        });
    }

    function cells(line) {
        var s = line.trim();
        if (s.charAt(0) === '|') s = s.slice(1);
        if (s.charAt(s.length - 1) === '|' && s.charAt(s.length - 2) !== '\\') s = s.slice(0, -1);
        return s.split(/(?<!\\)\|/).map(function (c) { return c.trim().replace(/\\\|/g, '|'); });
    }

    var TABLE_SEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

    function align(sep) {
        return cells(sep).map(function (c) {
            var left = c.charAt(0) === ':', right = c.charAt(c.length - 1) === ':';
            return left && right ? 'center' : right ? 'right' : left ? 'left' : '';
        });
    }

    function cell(tag, text, how) {
        // a class, not a style attribute: the chat's CSP allows no inline style
        return '<' + tag + (how ? ' class="md-' + how + '"' : '') + '>' + renderInline(text) + '</' + tag + '>';
    }

    function render(markdown) {
        var escaped = escapeHtml(markdown == null ? '' : markdown);
        var lines = escaped.split(/\r?\n/);
        var html = [];
        var list = null;          // 'ul' | 'ol'
        var para = [];

        function closePara() {
            if (para.length) {
                html.push('<p>' + para.map(renderInline).join('<br>') + '</p>');
                para = [];
            }
        }
        function closeList() {
            if (list) {
                html.push('</' + list + '>');
                list = null;
            }
        }
        function closeAll() {
            closePara();
            closeList();
        }

        for (var i = 0; i < lines.length; i++) {
            var line = lines[i];
            var fence = /^\s*(```|~~~)\s*([\w+-]*)\s*$/.exec(line);
            var heading = /^(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line);
            var bullet = /^\s*[-*+]\s+(.*)$/.exec(line);
            var numbered = /^\s*(\d{1,9})[.)]\s+(.*)$/.exec(line);
            var quote = /^\s*&gt;\s?(.*)$/.exec(line);

            if (fence) {
                closeAll();
                var code = [];
                for (i += 1; i < lines.length && !new RegExp('^\\s*' + fence[1] + '\\s*$').test(lines[i]); i++) {
                    code.push(lines[i]);
                }
                html.push('<pre><code' + (fence[2] ? ' data-lang="' + fence[2] + '"' : '') + '>' +
                          code.join('\n') + '</code></pre>');
            } else if (line.indexOf('|') !== -1 && i + 1 < lines.length && TABLE_SEP.test(lines[i + 1]) &&
                       lines[i + 1].indexOf('-') !== -1) {
                closeAll();
                var head = cells(line), how = align(lines[i + 1]);
                var out = ['<div class="md-table"><table><thead><tr>'];
                head.forEach(function (c, k) { out.push(cell('th', c, how[k])); });
                out.push('</tr></thead><tbody>');
                for (i += 2; i < lines.length && lines[i].indexOf('|') !== -1 && lines[i].trim() !== ''; i++) {
                    var row = cells(lines[i]);
                    out.push('<tr>');
                    for (var k = 0; k < head.length; k++) out.push(cell('td', row[k] || '', how[k]));
                    out.push('</tr>');
                }
                i -= 1;
                out.push('</tbody></table></div>');
                html.push(out.join(''));
            } else if (heading) {
                closeAll();
                var level = Math.min(heading[1].length + 2, 6);
                html.push('<h' + level + '>' + renderInline(heading[2]) + '</h' + level + '>');
            } else if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) {
                closeAll();
                html.push('<hr>');
            } else if (bullet || numbered) {
                closePara();
                var kind = bullet ? 'ul' : 'ol';
                if (list !== kind) {
                    closeList();
                    html.push(kind === 'ol' && numbered[1] !== '1' ? '<ol start="' + Number(numbered[1]) + '">'
                                                                     : '<' + kind + '>');
                    list = kind;
                }
                var item = bullet ? bullet[1] : numbered[2];
                var task = /^\[([ xX])\]\s+(.*)$/.exec(item);
                html.push(task ? '<li class="md-task">' + (task[1] === ' ' ? '☐ ' : '☑ ') +
                                 renderInline(task[2]) + '</li>'
                               : '<li>' + renderInline(item) + '</li>');
            } else if (quote) {
                closeAll();
                var quoted = [quote[1]];
                while (i + 1 < lines.length && /^\s*&gt;\s?(.*)$/.test(lines[i + 1])) {
                    i += 1;
                    quoted.push(/^\s*&gt;\s?(.*)$/.exec(lines[i])[1]);
                }
                html.push('<blockquote>' + quoted.map(renderInline).join('<br>') + '</blockquote>');
            } else if (line.trim() === '') {
                closeAll();
            } else {
                closeList();
                para.push(line.trim());
            }
        }
        closeAll();
        return html.join('');
    }

    window.KnovasMarkdown = { render: render, escapeHtml: escapeHtml };
})();
