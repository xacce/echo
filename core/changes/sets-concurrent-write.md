bump: patch
core: two builds of one tree running at once no longer collide on the set cache: a set another process wrote meanwhile is taken as is (on Windows the second replace used to fail with WinError 32).
