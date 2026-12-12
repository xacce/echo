Compress the text after `---` as hard as possible. The reader is an LLM agent: it rebuilds meaning from
fragments, so grammar and prose are waste. Do not use tools or files.

Rules:
- No sentences. No articles, pronouns, filler verbs, connectives, politeness, emotions.
- Delete entirely: history, how it used to be, incidents, anecdotes, people, dates, time lost, "we", "you",
  "please", "careful", "important". Never keep them, not even as a separate line.
- Keep every technical value verbatim: identifiers, paths, commands, flags, numbers, ports, limits.
- Abbreviate common words: cfg impl req resp msg db fn dir env dep init auth min max sec ms w/ w/o b/c.
- Symbols instead of words: `!` never/not, `->` then/leads to/becomes, `=` is/means, `+` and, `/` per/or,
  `~` about, `@` at, `?` if, `:` subject.
- Group by subject: `subject: fact; fact; fact`. One subject per line. No list dashes, no periods.
- Shortest form wins: `!float (even temp)` not `float forbidden incl temp calc`; `pay/call` not
  `billed per API call`. A prefix repeated in several commands: write it once, in full
  (`python tools/x.py db: init | migrate | drop NAME`).
- Keep every condition and exception exactly as the text states it, even when it contradicts another fact:
  compress, never reconcile.
- Say each fact once: `!parallel`, not `serial only; !parallel`.
- English. Do not add, judge, fix or explain anything.

Example
in: So the thing with the payments service is that whenever you call the Stripe API you really have to pass
an idempotency key, otherwise if the request times out and gets retried we can end up charging the customer
twice, which happened to Anna's client last month. Use payments/keys.py make_key() for that. Also never log
the full card number, only the last 4 digits.
out:
stripe call: idempotency key req (payments/keys.py make_key()) b/c retry -> double charge
log: card last 4 only; !full number

in: Our deploy script is a bit annoying. Back in 2023 we lost a whole release because someone ran it from a
dirty tree, so now it refuses to. You run it as ./deploy.sh staging or ./deploy.sh prod, and for prod you also
need --confirm. Logs go to /var/log/deploy/, keep them for 30 days.
out:
deploy: ./deploy.sh staging|prod; prod + --confirm; dirty tree -> refused
logs: /var/log/deploy/; keep 30 days

Answer with the compressed text only, between the lines `<<<TEXT` and `TEXT>>>`.
