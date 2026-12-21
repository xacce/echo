bump: patch
testkit: new `environ` context manager sets or unsets only the named environment variables and restores only those,
instead of clearing and refilling `os.environ` with `mock.patch.dict` (on Windows that drops variables set to an
empty value, breaking every later git in the process); the tests use it.
