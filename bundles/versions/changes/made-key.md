bump: patch
versions api 3. `versions make --key K` notes, together with the tag, that K made this version; `versions made K` answers it (JSON {version, commit, tag: the object the tag held}; exit 3: none), whatever failed after the tag, and never a tag that was there, came from another clone or took the tag's place. `versions made K --forget` drops the note.
