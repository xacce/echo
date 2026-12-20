bump: minor
`run --parallel N` lowers the slots this run borrows: it borrows the smaller of N and the setting `parallel` (0: none, the run stays in its folder), the filler included; the setting stays the default and the upper limit.
