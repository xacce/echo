bump: patch
`catalog set` / `unset` without `--file` write where the catalog reads the section: the local file that holds it, else the area's flat file (`knowledge/<area>.md`), else `knowledge/<area>/<tag>.md`. A set no longer splits an area kept in one flat file into a second file; a section held by two local files asks for `--file`.
