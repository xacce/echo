bump: patch
An explicit ARC request keeps the applied test_timeouts bounds of the timeouts in its report as a separate `bounds` map alongside `results`, handed to the callback so a timeout at the starting commit is named at its own bound.
