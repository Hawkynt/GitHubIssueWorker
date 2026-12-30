# Copilot CLI fixtures

| File | Provenance |
| --- | --- |
| `first-run.ndjson` | Captured from `copilot -p … --output-format json --allow-all-tools --allow-all-paths --no-ask-user --no-auto-update --disable-builtin-mcps --deny-tool "shell(git push)" --deny-tool "shell(gh)"` (Copilot CLI 1.0.115, stdin closed, model left to Auto) on 2026-11-25. The run created one file with `apply_patch` and answered `done`. Work paths replaced by `C:\work`, the account home by `C:\Users\user`. |
| `resume.ndjson` | Captured from the same session continued with `--resume=<id> --usage-output-file usage.json`, same day and version. The stream has no `session.start`; the `result` carries the session id. |
| `usage-output.json` | The `--usage-output-file` written by that resumed run. It covers the whole session (both prompts). |
| `model-unavailable.ndjson`, `model-unavailable.stderr` | Captured from a run with `--model no-such-model --reasoning-effort high`: exit 1, the reason only on stderr. |
| `model-error.ndjson` | The non-ephemeral events of a captured run with `--model gpt-6-luna --reasoning-effort low`: the failure arrives as a `session.error` event. The `id`s of the first two lines are not the captured ones. |
| `usage-limit.ndjson` | **Not captured**: a limit cannot be provoked on demand. Built from the `session.error` shape above and the message texts listed by `copilot help limits` (1.0.115): "You've hit the rate limit for this model.", "You've hit your session rate limit.", "You've reached your weekly rate limit.", "You've hit your rate limit.". The `errorType` value is a guess. Replace it with a real capture when one occurs. |
