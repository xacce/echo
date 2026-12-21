bump: patch
Tests no longer leave fixture temp directories in %TEMP% on Windows: fixtures remove their temporary roots with chmod and retry, leaving a locked root for the sweep instead of failing the test, and a test run deletes testkit's leftover roots older than a day before starting, including old `echo-tests-` fixture directories with the bare clone layout.
