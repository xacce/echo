bump: patch

Bundles `arc` 4 and `tests` 24. The dev branch had already taken `arc` 3 and `tests` 23 (the `arc-results` note) when
this chain changed the same bundles, so the chain's copies are one version above dev's; a project upgrading from a
released echo gets the changes the branch's notes describe in one step.

    python _echo/echo.py bundle upgrade
