bump: patch
Generated launchers choose their Python by platform: `python` on Windows (a bare `python3` there is often the
Store stub), `python3` elsewhere. The git hook stubs, the `echo-install` shim and `api.python_launcher()` use it;
the next `echo-install init`, `attach` or `use` rewrites a project's stubs and `echo-install self` rewrites the shim.
