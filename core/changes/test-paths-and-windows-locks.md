bump: patch
`echo test` and `echo test --list` now find tests even when the project path contains `..` or uses a Windows short name.
On Windows, builds briefly retry publishing an artifact if a temporary file lock blocks the rename.
