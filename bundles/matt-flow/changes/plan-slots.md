bump: minor
Generators can pass a slot tag to `flow.plan(path, slot_tag=...)`. Each step and its session use the tag for slot reservations. Plans without a tag retain the project's usual slot selection.
