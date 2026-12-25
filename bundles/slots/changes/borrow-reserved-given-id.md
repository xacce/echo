bump: minor
`slots.borrow_reserved(..., reservation=ID)` reserves under an id the caller made and saved before borrowing, so a caller stopped inside its borrow (ARC's dispatcher during the checkout) finds the slot by that id on its restart and gives back only that one (`release(..., expected=ID)`); without it a new id is made, as before. api 3: ARC claims every slot so.
