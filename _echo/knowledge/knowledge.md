knowledge

Core echo_lib: project, changes (dictionaries). Catalog: bundles/catalog/files/scripts/catalog_lib.

## code
Areas and tags change through echo_lib/changes.py: it journals and fires echo:dictionary-changed; the catalog (catalog_lib/changes.py) rebuilds the index and drops knowledge on it. Knowledge changes go through catalog_lib/changes.py. Limits: description 50, common text 100, tag text 500 chars; no cyrillic. Area `*` = any area: tag texts only, file _all.md. The core works without the catalog: echo_lib reaches catalog_lib by events (and bundle validate, to parse).
