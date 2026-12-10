*

## code
Tests: `python -m tests` (parallel; names narrow it); add tests in tests/ with the change. Code, knowledge, docs: English.
Before changing files: `python _echo/echo.py run pr start <task>`. It starts your branch from the current dev branch (`branches.dev` in _echo/config.json, default main). Never commit to main or the dev branch.
echo is a product with consumers. When the user says something in echo works badly (a split, a prompt, a default, a pipeline step, a skill), the fix goes into echo for every consumer: the bundle, skill, script or default under bundles/, with a migration; then the current case is redone with the fixed tool. A local workaround (only this chain, task or project) is never the fix.
Same for you using echo here: a skill step you skipped or a default you left implicit is a defect of that skill: fix the skill and tell the user what was implicit.
