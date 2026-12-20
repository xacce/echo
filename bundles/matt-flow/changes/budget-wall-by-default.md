bump: patch
Describe the tests budget as wall seconds by default, discounted for measured CPU load from other processes up to `load_cap` only with the tests setting `load_cap` > 1, in the help, settings and over-budget messages sent back to agents. The settings descriptions changed, so the unit's api rises to 3.
