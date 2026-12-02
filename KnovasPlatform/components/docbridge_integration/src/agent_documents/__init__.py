"""Agent documents: Markdown documents that AI agents and people write, view, edit and download in the Platform,
and that the Brain ingests (plan docs/superpowers/plans/2026-12-02-agent-documents.md).

- ``passes``: the one check before every action (off until the Knovas side exists, D11).
- ``store``: the rows (migration 0029) and the files, one per version.
- ``render``: Markdown to safe HTML, escaped before it is formatted.
- ``brain``: sends saved documents to the Brain and removes deleted ones.
- ``settings``: the module's switch.
"""
