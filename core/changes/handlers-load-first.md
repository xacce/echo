bump: patch
`point(...).handlers()` loads every in-process handler in the caller's thread before it hands the runs out, so an owner
that runs them in threads (`versions status`) no longer imports modules in several threads at once, which could give a
reporter a partly initialized module (`typing` has no attribute `ClassVar`).
