bump: minor
`tasks:handed-in`: a hand-in tells the task's work context (`Store.work_context`: its id, type, title, status, areas,
fields, the roots of every chain it belongs to - a closed chain's too - and its hand-in) to every unit that links
something to the task. `chain_roots(TASK, live=False)` answers a closed chain's roots as well, so a link kept to a
chain outlives it. Handlers of the new point record there (tests: the tests a task made, with its creator, chain roots,
areas and commit); a repeated hand-in tells it again. The point is api 3: a unit contributing to it needs `tasks >= 3`.
