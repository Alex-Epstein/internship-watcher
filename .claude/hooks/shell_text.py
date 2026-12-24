#!/usr/bin/env python3
"""shell_text.py: what a shell command runs, for push_gate.py.
Ported unchanged from the FXE-Tennis repo (2026-12-24); its tests live in
tests/test_hooks.py here.

  shell_text.py bare            stdin: hook JSON. Prints the command with
                                comments, quoted text and heredoc bodies taken
                                out, so words inside a message are not taken
                                for a command. Text that does run stays:
                                $(...), backticks, bash -c "...", eval, a
                                heredoc fed to a shell. If it cannot be read
                                (a quote never closes), the whole command is
                                printed, so a rule errs toward applying.
  shell_text.py folder NEEDLE   the folder NEEDLE runs in: the session's cwd
                                moved by each cd before it, or git -C.

2026-12-20: a push was refused because a quoted sentence held the word. The
first fix used regular expressions and let real pushes through (review of
2026-12-22)."""
import json, os, re, sys

SH = r"(?:ba|z|da)?sh\b"
# Quoted text after one of these is run, not read.
RUNS_TEXT = re.compile(r"(?:\b" + SH + r"[^\n;|&]*\s-\w*c|\b(?:su|sudo)\b[^\n;|&]*\s-\w*c|\beval"
                       r"|\b(?:ssh|tmux|screen)\b[^\n;|&]*|\b" + SH + r"[^\n;|&]*<<<)\s*$")
PIPED = re.compile(r"[^\n;&]*\|\s*(?:sudo\s+)?(?:/\S*/)?" + SH)
SHELL = re.compile(r"(?:^|[\s;|&(/])" + SH + r"|\bssh\b|(?:^|[\s;|&(])(?:source|\.)\s")


class Unread(Exception):
    pass


class Out(list):
    """The text so far, remembering its last line (re-joining it all for every
    quote took 42 seconds on a very long command)."""
    last = ""

    def append(self, x):
        super().append(x)
        self.last = x.rsplit("\n", 1)[1] if "\n" in x else self.last + x

    def line(self):
        return self.last


def scan(t, i=0, end=None):
    """Code text from t[i:] up to `end` (')' or '`' or None), and where it stopped."""
    out, waiting = Out(), []
    line = out.line
    while i < len(t):
        c = t[i]
        if end and c == end:
            return "".join(out), i + 1
        if c == "\\":
            out.append("" if t[i:i + 2] == "\\\n" else t[i:i + 2]); i += 2
        elif c == "#" and (i == 0 or t[i - 1] in " \t\n;|&("):
            while i < len(t) and t[i] != "\n":
                i += 1
        elif c == "'" or t.startswith("$'", i):
            ansi = c == "$"
            j = i + (2 if ansi else 1); s = j
            while j < len(t) and t[j] != "'":
                j += 2 if ansi and t[j] == "\\" else 1
            if j >= len(t):
                raise Unread
            run = RUNS_TEXT.search(line()) or PIPED.match(t, j + 1)
            out.append("\n" + t[s:j] + "\n" if run else "Q"); i = j + 1
        elif c == '"':
            keep = RUNS_TEXT.search(line()); i += 1; s = i; inner = []
            while i < len(t) and t[i] != '"':
                if t[i] == "\\":
                    i += 2
                elif t.startswith("$(", i):
                    code, i = scan(t, i + 2, ")"); inner.append(code)
                elif t[i] == "`":
                    code, i = scan(t, i + 1, "`"); inner.append(code)
                else:
                    i += 1
            if i >= len(t):
                raise Unread
            keep = keep or PIPED.match(t, i + 1)
            out.append("\n" + t[s:i] + "\n" if keep else "Q" + "".join("\n" + x + "\n" for x in inner)); i += 1
        elif t.startswith("${", i):
            j = t.find("}", i)
            if j < 0:
                raise Unread
            out.append("V"); i = j + 1
        elif t.startswith("$(", i):
            code, i = scan(t, i + 2, ")"); out.append("\n" + code + "\n")
        elif c == "`":
            code, i = scan(t, i + 1, "`"); out.append("\n" + code + "\n")
        elif c == "(":
            code, i = scan(t, i + 1, ")"); out.append("(\n" + code + "\n)")
        elif t.startswith("<<<", i):
            out.append("<<<"); i += 3
        elif t.startswith("<<", i):
            m = re.match(r"<<(-?)[ \t]*(?:'([^'\n]+)'|\"([^\"\n]+)\"|\\?([\w.-]+))", t[i:])
            if not m:
                out.append("<<"); i += 2; continue
            waiting.append((m.group(2) or m.group(3) or m.group(4), bool(m.group(1))))
            out.append(" HEREDOC "); i += m.end()
        elif c == "\n":
            fed = SHELL.search(line()); out.append("\n"); i += 1
            for word, tabs in waiting:
                body = []
                while True:
                    if i >= len(t):
                        raise Unread
                    j = t.find("\n", i); j = len(t) if j < 0 else j
                    row = t[i:j]; i = j + 1
                    if (row.lstrip("\t") if tabs else row) == word:
                        break
                    body.append(row)
                if fed:
                    out.append("\n".join(body) + "\n")
            i = min(i, len(t)); waiting = []
        else:
            out.append(c); i += 1
    if end or waiting:
        raise Unread
    return "".join(out), i


def bare(cmd):
    try:
        return scan(cmd)[0]
    except (Unread, RecursionError):
        return cmd


def folder(cmd, needle, cwd):
    word = r"(\"[^\"]+\"|'[^']+'|[^\s;&|)]+)"
    plain = lambda w: os.path.expandvars(os.path.expanduser(w.strip("\"'")))
    at = re.search(re.escape(needle).replace(r"git\ push", r"git(?: -C (?:\"[^\"]+\"|'[^']+'|\S+))? push"), cmd)
    head = cmd[:at.start()] if at else cmd
    here = cwd or os.getcwd()
    for w in re.findall(r"(?:^|&&|;|\|\||\(|\n)\s*cd\s+" + word, head):
        here = os.path.join(here, plain(w))
    named = re.match(r"git -C " + word, at.group(0)) if at else None
    if named:
        here = os.path.join(here, plain(named.group(1)))
    return here if os.path.isdir(here) else cwd


if __name__ == "__main__":
    d = json.load(sys.stdin)
    cmd = d.get("tool_input", {}).get("command", "")
    print(bare(cmd) if sys.argv[1] == "bare" else folder(cmd, sys.argv[2], d.get("cwd", "")), end="")
