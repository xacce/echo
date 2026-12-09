bump: minor
A released chain is static by default: until its root is done or dropped, no new task or dependency touches it, and an agent running one of its tasks cannot make tasks (the refusal sends it to `finding`). `run tasks release ID --dynamic` makes a chain that may grow; a task added to it starts open. `run tasks chain ID [static|dynamic]` reads or switches the mode. Chains released before the upgrade are not tracked and stay open to new tasks.

    python _echo/echo.py bundle upgrade
