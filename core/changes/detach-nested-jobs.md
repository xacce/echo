bump: patch
Windows: a process detached (`api.detach`) from a job that allows breakaway, nested in a session's job that does not, no longer stays in the session's job without a word: it is seen before it runs, and WMI starts it outside. Without WMI it still starts, out of every inner job that lets it go, with the warning that it dies with the session.
