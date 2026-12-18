"""A connector over an HTTP/JSON API, driven by a configuration (SS-1714, the connector kit's custom connector).

The kit owns everything but the configuration: paging (``cursor``, ``offset``, ``page``, ``none``), the record per
item, its version (the item's own change field, else a hash of what the record carries), the state, the tombstones and
the generation after a complete listing, the credential bound to one host, retries and code-only errors, the dump of a
source's stream for a mapping run, the site loop behind Knovas Link (``knovas_connector_kit.site``), and recording and
replaying the API's answers for offline tests (``replay``). A connector package holds its ``connector.json``
(``spec``), optionally a ``transform`` of each item, and its tests. ``knovas_connector_kit.openapi`` writes such a
package from an OpenAPI 3 description.

Reading only: a connector made this way declares no action.
"""
