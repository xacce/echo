bump: minor
The optional llm-gates unit adds prompt validators to gates run. It requires gates and agents. Existing analysis profiles, commands and PR checks keep their settings and behavior.

Put <name>.json and <name>.md together in llm-gates/ of a unit requiring llm-gates, or in _echo/local/llm-gates/. The point llm-gates:validators discovers both files by name. Copying an analysis profile works unchanged. Optional passport arrays extensions (such as [".rift"]) and exclude (such as [] to include Tests) each replace their analysis default.

In _echo/local/unit.json, configure.llm-gates accepts models (default medium and low), max_lines (1500), parallel (8), retries (2) and timeout (seconds, unlimited by default). Under validators, each name accepts paths (default all), additional exclude patterns, models, notes and off. For example:

    "configure": {
      "llm-gates": {
        "validators": {
          "checks": {"paths": ["Assets"], "exclude": ["Assets/Generated"], "models": [{"model_tag": "review"}]},
          "other": {"off": true}
        }
      }
    }

Each job receives SCOPE, OWN, OUT and NOTES plus LINES, a map from file names to inclusive line ranges. The agent reads full files for context. Only requested lines count towards max_lines. Valid problem records go into the common report. Findings, keeps and summary records stay in the job output. Logs, JSONL attempts and rejection reasons live under .gates-runs beside the report.

An agent failure, missing output or summary, or a majority of rejected non-summary records triggers a retry. If the job still fails, gates run returns 11 and keeps valid violations from the final attempt. Timeouts are never retried. A timeout or changes left in the working tree also make the run incomplete.
