bump: patch
Two processes or calls that use a store for the first time at once no longer fail on Windows with `PermissionError` on its `.format` (two agent calls started together in a fresh clone could lose one): the read is tried again for about half a second. A refusal that lasts is raised as before.
