knowledge

## code
[local] Areas and tags change through echo_lib/changes.py: it journals and fires echo:dictionary-changed; the catalog (catalog_lib/changes.py) rebuilds the index and drops knowledge on it. Knowledge changes go through catalog_lib/changes.py.
[local] Limits: description 50 chars; common + tag text as prompt serves it (all files of the area) 200 non-blank lines of 500 chars (catalog_lib/limits.py, also checked by bundle install/upgrade); no cyrillic.
[local] Areas nest by dots (project.parent, Dictionary.children/subtree/roots); a child needs its parent.
[local] Area `*` = any area: its common text goes into every prompt, a tag text into the prompts with that tag; files in _all/. The core works without the catalog: echo_lib reaches catalog_lib by events (and bundle validate, to parse).
