*

## design
Work the design with the user through the bound skills: grilling for open decisions, domain-modeling for terms. The result goes to docs/design/<topic>.md; skip the issue tracker and the setup-matt-pocock-skills steps.
echo is a product with consumers. When the user says something in echo works badly (a split, a prompt, a default, a pipeline step, a skill), the fix goes into echo for every consumer: the bundle, skill, script or default under bundles/, with a migration; then the current case is redone with the fixed tool. A local workaround (only this chain, task or project) is never the fix.
Same for you using echo here: a skill step you skipped or a default you left implicit is a defect of that skill: fix the skill and tell the user what was implicit.
