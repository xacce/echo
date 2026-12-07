# Upstream

Skills from https://github.com/mattpocock/skills (MIT, see LICENSE), commit
b2fb44151ea2afdfc7a15b5928eff495285e2dc4 (plugin version 1.3.2): the skills listed in its
`.claude-plugin/plugin.json`, copied unchanged into `files/skills/`.

To update: copy those skills again from a newer commit, bump `version` in `bundle.json`, update this file.
The skills land in the catalog (`_echo/skills/`) unbound; bind them with `python _echo/echo.py skill bind`.
