bump: minor
Tests marked red on purpose: `tests red add ID --why TEXT` / `red clear ID` / `red` (store tests:marks, in git). A run and the PR's check expect a marked test red: red is as expected (`red as marked: ID`), passed or skipped is a failure (`failed: ID (marked red, but it passed ...)`); the filler never picks a marked test. api 5.
