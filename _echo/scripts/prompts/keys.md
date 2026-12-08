Write search keys for the project knowledge text after `---`. Do not use tools or files.

An agent searches the knowledge by one or two words and must find this text whenever it is what the agent
needs, also when its words differ from the text's. Write the words it would search with.

Rules:
- One key per line, 1 or 2 words, lowercase English. 5 to 25 keys, the most likely searches first.
- Cover: what the text is about; the task an agent is doing when it needs it (`deploy`, `write tests`);
  synonyms and other usual names (`db` / `database`, `release` / `ship`); the broader topic (`money` for cents);
  identifiers, commands, files, tools named in it, each as a single word (`alembic`, `money.py`).
- No keys for words only mentioned in passing, no generic words (`code`, `project`, `rule`, `use`, `file`),
  no keys that fit any text of this project: the project's or tool's own name, its main script or CLI
  (`echo`, `echo.py`, `_echo` when the text is about echo), the language (`python`).
- Nothing but the keys.

Example
area: billing / tag: code
text: billing: amounts = int cents, type Money (billing/money.py); !float for money
out:
<<<KEYS
money
amount
cents
float
rounding
price
currency
money type
billing
money.py
KEYS>>>

Answer with the keys only, between the lines `<<<KEYS` and `KEYS>>>`.
