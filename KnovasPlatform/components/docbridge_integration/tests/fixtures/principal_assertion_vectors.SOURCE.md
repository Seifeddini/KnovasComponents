# Source of `principal_assertion_vectors.json`

A byte-for-byte copy of the shared vectors for signed notes (principal assertions), epic SS-697 phase 2 (SS-666,
SA-03; test T-SERVED-8 there):

- repository: `Seifeddini/KnowledgeBase`
- path: `knovas-software/app/tests/fixtures/principal_assertion_vectors.json`
- commit: `465ce12bc0f8fdf286efcd1900bde22240d89866` (branch `SS-697-p2-signed-journey`, pull request #494)
- SHA-256 of the file: `cbb1d5fb8e77bb57350c9c480817349ab1d534e1217d359d51842b6bd2f42219`

Never edit it here. KnowledgeBase regenerates it with
`knovas-software/app/tests/fixtures/make_principal_assertion_vectors.py`; copy a new version over this one, update
the commit and the hash above, and `tests/test_principal_assertion_vectors.py` checks both. Its two keys are
TEST ONLY: each is derived from a published sentence, and neither may be registered for a real company.
