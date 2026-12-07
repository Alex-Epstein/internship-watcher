# Prompt log

Every prompt typed in this repo's Claude Code chat is appended here verbatim
(`.claude/hooks/log_prompt.sh`, UserPromptSubmit), followed by Claude's reply
(`.claude/hooks/log_response.sh`, Stop). One file per month, newest at the bottom.
Secrets and IDs are redacted by `.claude/hooks/prompt_log_lib.py`.

The monthly files are **gitignored** because this repo is public. Only this README
is committed. After a compaction or resume, `.claude/hooks/replay_log.sh`
(SessionStart) prints the last 3 prompts so the summary can be checked against
the source.
