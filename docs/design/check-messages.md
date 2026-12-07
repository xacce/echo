# Check messages: make the agent think, not patch

An agent fixes what a check prints, and it fixes it reactively. `split the file` gets a file cut in half;
`DUPLICATE` gets a line deleted. The check passes and the cause stays: a file with several responsibilities,
an assembly nobody owns, a guarantee no layer owns.

## Classes of messages

- **Structural limits** (file, .csproj, Unity assembly, Rust crate). A symptom of architecture. The message
  states the fact and asks for the decision: which responsibilities live here, which boundary to split along,
  what a new assembly would own and depend on. Size-only cuts (Part1/Part2, Utils, Common) are named as not a
  fix. No boundary to name: stop and tell the user.
- **Analysis gate kinds** (defensive-checks profile). The line is a symptom; the cause is often elsewhere.
  Each kind has its own question (who owns the guarantee, who must learn about the failure, what each cause
  means to the caller). The advice lives in the profile's `.json` under `guidance` (`_` is the general note),
  so a new profile brings its own texts. The analysing agent still never recommends; only the gate prints
  advice.
- **Procedural guards** (pr push, slots, test tags, knowledge validation). Nothing to decide: a direct command
  is right. `tests check` only asks to tell a wrong test from wrong code.

## Format

One line per violation with the facts, then a blank line, then the guidance once per class (per kind for the
gate). Repeated per line, the paragraph stops being read.
