bump: minor
`tasks:handed-in`: a hand-in tells the task's work context (`Store.work_context`: its id, type, title, status, areas,
fields, the roots of the chains going that hold it at that moment, the branches its `chain:<name>` labels name and its
hand-in) to every unit that links something to the task. The context is built inside a guard: a context that cannot be
built (a broken field value, a store error) is a warning and the hand-in stands; the point is not told. Handlers of the
point record there (tests: the tests a task made, with its creator, chain roots, areas and commit); a repeated hand-in
tells it again. The point is api 3: a unit contributing to it needs `tasks >= 3`.
