*

## tests
python tests: unittest; tags = `@tags("exclusive", ...)` on method or class (never a speed); `tags` = no-op decorator in the project's test helpers (`def tags(*names): return lambda f: f`)
group: 1 class = 1 process = its group; setUpClass shared by its tests -> heavy setup there, new test into class w/ same setup; tests clean up after themselves (tearDown/tearDownClass)
