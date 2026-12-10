# Exclusion keys

Status: implemented (tasks 15, runner 18, studio 13). Part of [tasks.md](tasks.md).

## Concept

Some work must never run beside other work: two migrations on one database, two deploys to one target, two runs on
one device. Dependencies order tasks inside a chain; they say nothing about two chains, or about a task added
tomorrow. An **exclusion key** is a plain string (no spaces or commas, at most 100 characters). Whatever holds a
key keeps every other holder of it from running until it lets the key go.

A **holder** is one of:

| Holder | Declared by | Holds |
|---|---|---|
| a task | its type in tasks.d: `"exclusive": {"TYPE": ["KEY", ...]}` (a workflow bundle's type, say) | its type's keys |
| a task | the task's field `exclusive`: a key or a list of keys (`--field exclusive=db`) | its own keys, added to its type's |
| a chain | `run tasks chain ID exclusive KEY...`, `run tasks release ID --exclusive KEY` | the chain's keys |

There is nothing else to declare: tasks in a row that must hold a key together each declare it, and the key passes
from one to the next (handoff, below). `chain ID exclusive KEY... --remove` takes keys from the chain (all when none
named); `chain ID exclusive` alone shows what the chain declares. ID is the chain's root or any task of it, or a task
not released yet that nothing depends on (it will head its own chain); a task in several chains, or in none with
tasks depending on it (it heads no chain: keys under it would count for nothing), is refused. A chain's keys are the
user's call: a task run cannot set them. The field `exclusive` is checked on every write like any field.

## Spans

- **A task** holds its keys from its **first start** until it is **done or dropped** (draft and closed end it too).
  Rounds, repeats, retries and its finish are inside the span: a task back in `repeat` still holds. A **blocked** task
  keeps holding: a person lets the key go by dropping it; moved back to open or repeat it still holds and the runner
  takes it up before anyone waiting. A task done whose session or finish still runs holds until that ends.
- **Handoff**: a task that depends on a task holding key K (directly or along any dependency path) and declares K
  holds K with it, and when that one is **done** keeps K at once, started or not: no other claimant can take K
  between them, however long the dependent waits for its other dependencies or for a free place. So N consecutive
  tasks with K hold K from the first's start to the last's done. Tasks without K in between carry it too: in
  A(K) -> B -> C(K), C holds K through all of B (the owner's call: "along any length of dependency path"). Only these
  take a key over:
  - a dependent that was already out of draft when the holder was done: a task made or released later starts
    holding when it starts, like any other, and does not jump the tasks waiting by then;
  - a dependent that can still go: none of the tasks it depends on is dropped or closed. A dropped holder hands
    nothing over: dropping it frees the key.

  Two such dependents of one task (a fork) do not run together: the lower id goes first and holds the key, the other
  waits for it and holds nothing meanwhile. A task that started on its own (by hand, in the gap) is not overtaken by a
  task only handed the key.
- **A chain** holds from the start of its first task until its root is done or dropped. Its keys count only once the
  chain is released: a chain still in draft holds nothing.

A start is a durable fact: the runner logs `started` when it launches a session (its run in the runner's table counts
too, for work begun before the upgrade), and a person moving a task into `work` or `repeat` by hand starts it. The
runner's own claim (`taken by the runner`, a move to work before the prepare step) is no start: a task waiting for a
folder holds nothing yet.

## Conflict and order

Two holders conflict on a key they share unless one holds the other's tasks (a task inside a chain with the same key
is inside the chain's span, not against it) or one task depends on the other (they never run together anyway). Of two
conflicting holders that both hold, the one whose hold began first keeps the key (a handed-over hold began when the
key was handed over; the same moment: the lower id).

A **candidate** is a task the runner could start, repeat or continue (open, repeat, work). It waits while a
conflicting holder holds one of its keys. A step already running is never stopped: it finishes, and the next step
waits. When a key frees, of the candidates that could go now and need it, the one with the **highest priority** goes,
then the **lowest id**; the runner's random priority draw does not jump this queue (a drawn task behind a waiting one
for the same key is passed over). A candidate that cannot go anyway (its own session or a dependency's session or
finish still runs, it is suspended or in the backlog) comes before nobody: `show` and `list` leave it out the same way
the runner does, so they give the runner's reason.

## Where it lives

- `tasks_lib/exclusion.py` builds the holders and candidates from the store each time: statuses, dependencies, the log
  (`started`, `moved`), the runner's runs table, the table `chain_keys`, the fields `exclusive` and `priority`, and
  the workflow's `exclusive`. Nothing is kept in memory, so a restarted runner, or a second process, sees the same.
  Only what can hold is replayed: tasks with keys not done or dropped (or with a session or finish still running),
  the tasks with the same key they depend on, and the tasks of chains with keys still going; with no such task or
  chain it is a no-op, however much finished history the store keeps. `Store.get` reads it only when asked (`show`,
  `list`, `find(exclusion=True)`): the runner reads tasks often and needs none of it there.
- The runner checks `take()`: sessions to continue, `repeat` tasks and ready tasks alike; a waiting one is logged once
  per reason as the event `excluded` (`why: waits for KEY held by #N`). `run runner status` lists held keys and
  waiters. The runner needs tasks 15 (it says so and stops otherwise).
- `run tasks list` appends `[waits for KEY held by #N]`, `run tasks show` prints the task's keys, those it holds (and
  `KEY handed over from #N`) and why it waits; `--json` gives `exclusive: {keys, holds, handed, waits}`. Studio shows a
  `waits for KEY` tag. `run tasks exclusive` lists each declared key: who holds it, who waits.

## Declaring keys in a bundle

A workflow bundle whose type always needs a key declares it in its tasks.d file next to the type:

```json
{"types": {"deploy": {"prepare": "...", "finish": "..."}},
 "exclusive": {"deploy": ["deploy-target"]}}
```

Every `deploy` task then holds `deploy-target` from its first start until it is done (and hands it to a `deploy` task
depending on it). Files merge like the rest of the workflow; a bad key is refused when the workflow loads.
