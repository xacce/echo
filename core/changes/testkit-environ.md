bump: patch
testkit: new `environ` context manager sets or unsets only the named environment variables and restores only those,
including empty values on Windows, instead of clearing and refilling `os.environ` with `mock.patch.dict` (which drops
them there and breaks every later git in the process); the tests use it.
