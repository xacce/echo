bump: patch
The owner check runs again only when its notes went back and its next notes still would (fewer than 3 rounds of CHANGES): a round of red tests alone never reruns it, and the answer of such a round speaks only of the tests.
Red marks: the work's agent may mark a test red on purpose (`tests red add`); the work's tests and its PR check expect it red. The chain's end and post-merge tests take every mark off first (committed on the chain's branch): there every test must pass, and no mark reaches the dev branch. Requires tests api 5.
