bump: patch
opencode runs calls without tools (text tasks): such a call runs as an agent with every permission denied, so opencode
sends the model no tool. Before, opencode refused them ("opencode cannot disable all tools") and a text call never
reached a model it serves, whatever the tag's priority.
