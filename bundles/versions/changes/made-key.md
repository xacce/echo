bump: patch
versions api 3. `versions make --key K` notes, together with the tag, that K made this version; `versions made K` answers it (JSON {version, commit}; exit 3: none), whatever failed after the tag, and never a tag that was there or came from another clone. `versions made K --forget` drops the note.
