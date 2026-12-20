bump: minor
`slots.borrow_reserved` borrows as `borrow` does and returns `(path, reservation id)`, so a caller can release only the reservation its own borrow made (`release(..., expected=id)`) and never another holder's; `borrow` still returns just the path.
