knowledge

echo_lib: project, knowledge, base, changes, index, records, stats, validate.

## code
Every change to knowledge or dictionaries goes through echo_lib/changes.py: it journals and rebuilds the index. Limits: description 50, common text 100, tag text 500 chars; no cyrillic. Area `*` = any area: tag texts only, file _all.md.
