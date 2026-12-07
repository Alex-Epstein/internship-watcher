"""Shared helpers for the prompt log hooks (UserPromptSubmit, Stop, SessionStart).

Log: docs/prompt-log/YYYY-MM.md, verbatim, newest at the bottom. GITIGNORED
(public repo; prompts carry private details). Format matches the FXE chat's log so
the Sunday practices loop reads it. Every redaction rule below exists because of a
real leak or near-miss in the FXE repo (see its 2026-12-06 handoff).
"""
import datetime, json, os, re, subprocess

LOG_DIR = "docs/prompt-log"
SKIP_PREFIXES = ("<task-notification", "<cross-session-message", "<system-reminder")


def redact(t: str) -> str:
    t = re.sub(r"\b\d{3}-\d{2}-\d{4}\b", "[redacted id number]", t)
    t = re.sub(r"(?i)\b(ssn|social security)[^\n]*", r"\1 [redacted]", t)
    t = re.sub(r"(?i)\b(routing|account|acct|iban|card)( number| no\.?| #)?[ :#\s]*\d[\d -]{6,}", r"\1 [redacted]", t)
    t = re.sub(r"(?<![\w.-])(?!20\d{12}(?!\d))\d{9,17}(?![\w.-])", "[redacted number]", t)
    t = re.sub(r"(?i)\b(swift|bic)( code)?[\s:#]*[A-Z0-9]{8,11}\b", r"\1 [redacted]", t)
    t = re.sub(r"\b(?:\d[ -]?){13,19}\b", "[redacted long number]", t)
    t = re.sub(r"\b(sk|rk|pk)_(test|live)_[A-Za-z0-9]{8,}", r"[redacted Stripe \2 key]", t)
    t = re.sub(r"\bwhsec_[A-Za-z0-9]{8,}", "[redacted webhook secret]", t)
    t = re.sub(r"\bsb_secret_[A-Za-z0-9_-]{8,}", "[redacted Supabase secret]", t)
    t = re.sub(r"\bsk-ant-[A-Za-z0-9_-]{10,}", "[redacted Anthropic key]", t)
    t = re.sub(r"\b(ghp|gho|ghs|ghu)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}", "[redacted GitHub token]", t)
    t = re.sub(r"\bya29\.[A-Za-z0-9_-]{20,}", "[redacted Google token]", t)
    t = re.sub(r"\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}", "[redacted token]", t)
    t = re.sub(r"token_hash=[0-9A-Fa-f]{20,}", "token_hash=[redacted]", t)
    t = re.sub(r"\b\d{2}-\d{7}\b", "[redacted EIN]", t)
    t = re.sub(r"(?i)\b(born on|date of birth|dob)\b[: ]*[^\n]*", r"\1 [redacted]", t)
    t = re.sub(r"(?i)\b(password|passcode|passwd|pw)\s*[:=]\s*\S+", r"\1: [redacted]", t)
    t = re.sub(r"\b\d{2,6} (?:[A-Z][a-z]+ ){1,3}(?:Lane|Ln|Street|St|Road|Rd|Drive|Dr|Avenue|Ave|Court|Ct|Circle|Cir|Way|Boulevard|Blvd|Place|Pl|Trail|Trl)\b\.?", "[redacted address]", t)
    t = re.sub(r"\+1 \(\d{3}\) \d{3}-\d{4}", "[redacted phone]", t)
    return t


def is_noise(text: str) -> bool:
    s = text.lstrip()
    return (not s) or s.startswith(SKIP_PREFIXES) or "[SYSTEM NOTIFICATION - NOT USER INPUT]" in text


def log_path(now=None) -> str:
    now = now or datetime.datetime.now()
    os.makedirs(LOG_DIR, exist_ok=True)
    p = os.path.join(LOG_DIR, now.strftime("%Y-%m") + ".md")
    if not os.path.exists(p):
        with open(p, "w") as f:
            f.write(f"# Prompt log {now:%Y-%m} (internship-watcher / Recruiting HQ chat)\n\n"
                    "Verbatim, newest at the bottom. Prompts by `.claude/hooks/log_prompt.sh` "
                    "(UserPromptSubmit), replies by `.claude/hooks/log_response.sh` (Stop). "
                    "Redacted by `prompt_log_lib.redact`. Gitignored: never commit.\n")
    return p


def branch() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True,
                              text=True, timeout=2).stdout.strip() or "?"
    except Exception:
        return "?"


def stamp(now=None) -> str:
    now = (now or datetime.datetime.now()).astimezone()
    return now.strftime("%Y-%m-%d %H:%M:%S %Z")
