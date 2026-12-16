/* What the person just sent stays on screen until the transcript shows it (chat.js; Siran, 13 and 16 Dec 2026:
 * "the question I post still disappears after posting before I get an answer").
 *
 * Why it can vanish: the agents service delivers a queued message as a ``user_message`` step in one transaction, but
 * the thread's ``steps`` counts model steps only. So the thread view drops the message from ``messages`` while
 * ``steps`` stays the same, and a screen that reloads the transcript only when ``steps`` moves shows neither.
 * Pure functions, so tests/test_chat.py runs them under node.
 */
(function () {
    'use strict';

    function contains(haystack, needle) { return !!needle && String(haystack || '').indexOf(needle) >= 0; }

    /** True when a message the screen saw waiting (ids) is no longer in the queue: it was delivered (or discarded)
     *  and the transcript must be read again, even though ``steps`` did not move. */
    function queueLeft(prevIds, messages) {
        var now = {};
        (messages || []).forEach(function (m) { now[m.id] = true; });
        return (prevIds || []).some(function (id) { return !now[id]; });
    }

    /** The goal a chat or orchestrator was started with is its person's first question (a task's goal is shown as
     *  «Ziel»; a hand-over's or a child's goal is not the person's words). */
    function personGoal(thread) {
        var t = thread || {};
        if (t.kind === 'task' || t.handed_from || t.started_by) return null;
        return t.goal ? String(t.goal) : null;
    }

    /** What to do with the echo of ``sent``: "done" once the transcript (or the chat's goal) shows it, "queued" while
     *  the queue still holds it (drawn there, echo kept), "show" in between. */
    function echoState(sent, steps, thread) {
        var t = thread || {};
        var inSteps = (steps || []).some(function (s) { return s.kind === 'user_message' && contains(s.text, sent); });
        if (inSteps || contains(personGoal(t), sent)) return 'done';
        if ((t.messages || []).some(function (m) { return contains(m.text, sent); })) return 'queued';
        return 'show';
    }

    window.KnovasChatEcho = { queueLeft: queueLeft, personGoal: personGoal, echoState: echoState };
})();
