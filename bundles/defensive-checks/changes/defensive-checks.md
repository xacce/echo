bump: minor
A new bundle, `defensive-checks` (requires `llm-gates`): the built-in profile of `analysis` as a validator of `gates run`, with the same prompt, kinds, grades and guidance. It holds only the two files `llm-gates/defensive-checks.md` and `.json`. A project that does not require it sees no change.

Require it, run `echo-install use` with the version the project is on, and it runs in every `gates run` on every source file, with agents, until `configure.llm-gates.validators.defensive-checks` says otherwise (`paths`, `exclude`, `models`, `notes`, `off`). `guidance` stays in the passport; the report of `gates run` does not print it.
