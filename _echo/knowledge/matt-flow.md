tasks.plan

plan: grilling (open decisions) + domain-modeling (terms) + to-spec -> docs/design/<topic>.md
unit of work: derive it from the code first (1 result + 1 check + reach), show it, the user agrees; 1 task = 1 unit
chain: plan-tasks skill: spec -> plan JSON (`unit`, a tier per task) -> `run mattflow plan FILE.json`; never `run tasks add` around it
release a chain only when the user says: `run tasks release <merge-dev id>` (printed by `mattflow plan`)
agents never run tests: build + `run tests lint`
merge conflicts: keep both sides; never take one side wholesale, never drop a test
