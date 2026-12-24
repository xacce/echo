bump: patch
A build no longer fails when Windows refuses for a moment to rename the built folder into place (`PermissionError`, WinError 5, while something such as an antivirus holds a new file open): the rename is tried again for about a second. A refusal that lasts is raised as before.
