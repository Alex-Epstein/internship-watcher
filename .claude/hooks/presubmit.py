#!/usr/bin/env python3
"""presubmit.py: the checklist an application must pass before its review is
marked shown (playbook item 23, "a submit checklist before any internship
application goes out"). submit_gate.py runs it first and REFUSES the shown
mark when a check fails, so no submit click can be unlocked for it.

  presubmit.py "<firm + program>" --resume <pdf> [--europe | --no-europe "<why>"]
  presubmit.py "<firm + program>" --no-resume "<why>"     (form has no resume upload)

Checks (refusals):
  - the resume PDF exists and has exactly `max_pages` pages (default 1)
  - its text matches every `require` pattern in the rules file
  - for a Europe application (--europe, or a Europe place or region in the
    name), its text matches every `europe_require` pattern
Warnings (never refuse): the text or page count could not be read, the PDF
is a base (untailored) resume, the rules file is missing.
Then it prints the rules file's reminders: what to check on the form itself.

The rules are personal facts, so they live in a gitignored file read at run
time (default resumes/presubmit.json, or $PRESUBMIT_RULES); nothing personal
is in this file, because the repo is public. Format:
  {"max_pages": 1,
   "require": [{"pattern": "<regex>", "why": "..."}],
   "europe_require": [{"pattern": "<regex>", "why": "..."}],
   "europe_name_re": "<regex, optional>",
   "base_dirs": ["resumes/base"],
   "reminders": ["..."], "europe_reminders": ["..."]}

Text extraction: pdftotext, else pypdf, else macOS PDFKit (osascript), else
none (a warning). Page count: pypdf, PDFKit, mdls, then a raw count.
Exit 0 = pass, 2 = refused.
"""
import json, os, re, shutil, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EUROPE_RE = (r"(?i)\b(london|ldn|dublin|amsterdam|ams|eu|uk|europe|european|emea|madrid|paris|zurich|"
             r"frankfurt|milan|barcelona|geneva|edinburgh|munich|berlin)\b")
PDFKIT_JS = """ObjC.import('PDFKit');
function run(argv) {
  var d = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(argv[0]));
  if (!d || d.isNil()) return '';
  var s = d.string;
  return d.pageCount + '\\n' + ((s && !s.isNil()) ? ObjC.unwrap(s) : '');
}"""


def rules_path():
    return os.environ.get("PRESUBMIT_RULES") or os.path.join(ROOT, "resumes", "presubmit.json")


def load_rules():
    try:
        return json.load(open(rules_path(), encoding="utf-8")), None
    except FileNotFoundError:
        return {}, f"no rules file at {rules_path()}, so only the file and page count were checked"
    except ValueError as e:
        return {}, f"rules file {rules_path()} is not valid JSON ({e}); only the file and page count were checked"


def read_pdf(path):
    """(pages or None, text or None, [how each was read])"""
    pages = text = None
    via = []
    if shutil.which("pdftotext"):
        try:
            r = subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True, text=True, timeout=20)
            if r.returncode == 0 and r.stdout.strip():
                text = r.stdout
                via.append("text: pdftotext")
        except Exception:
            pass
    try:
        import warnings
        warnings.filterwarnings("ignore")
        import pypdf
        reader = pypdf.PdfReader(path)
        pages = len(reader.pages)
        via.append("pages: pypdf")
        if text is None:
            t = "\n".join(p.extract_text() or "" for p in reader.pages)
            if t.strip():
                text = t
                via.append("text: pypdf")
    except Exception:
        pass
    if (pages is None or text is None) and sys.platform == "darwin" and shutil.which("osascript"):
        try:
            r = subprocess.run(["osascript", "-l", "JavaScript", "-e", PDFKIT_JS, os.path.abspath(path)],
                               capture_output=True, text=True, timeout=20)
            head, _, body = r.stdout.partition("\n")
            if r.returncode == 0 and head.strip().isdigit():
                if pages is None:
                    pages = int(head)
                    via.append("pages: PDFKit")
                if text is None and body.strip():
                    text = body
                    via.append("text: PDFKit")
        except Exception:
            pass
    if pages is None and shutil.which("mdls"):
        try:
            r = subprocess.run(["mdls", "-raw", "-name", "kMDItemNumberOfPages", path],
                               capture_output=True, text=True, timeout=10)
            if r.stdout.strip().isdigit():
                pages = int(r.stdout.strip())
                via.append("pages: mdls")
        except Exception:
            pass
    if pages is None:
        try:
            raw = open(path, "rb").read()
            n = len(re.findall(rb"/Type\s*/Page(?![a-zA-Z])", raw))
            if n:
                pages = n
                via.append("pages: raw count")
        except Exception:
            pass
    return pages, text, via


def parse(argv):
    opts = {"name": [], "resume": None, "europe": None, "no_europe": None, "no_resume": None}
    it = iter(argv)
    for a in it:
        if a == "--resume":
            opts["resume"] = next(it, None)
        elif a == "--europe":
            opts["europe"] = True
        elif a == "--no-europe":
            opts["no_europe"] = next(it, None) or ""
        elif a == "--no-resume":
            opts["no_resume"] = next(it, None) or ""
        else:
            opts["name"].append(a)
    opts["name"] = " ".join(opts["name"]).strip()
    return opts


def check(argv):
    """(refusals, warnings, notes, reminders) for one application."""
    o = parse(argv)
    rules, rules_warning = load_rules()
    refuse, warn, notes = [], [], []
    if rules_warning:
        warn.append(rules_warning)
    name = o["name"]
    if not name:
        refuse.append('name the application: shown "<firm + program>" --resume <pdf>')
    europe_re = rules.get("europe_name_re") or EUROPE_RE
    europe = bool(o["europe"]) or bool(name and re.search(europe_re, name))
    if o["no_europe"] is not None:
        if not o["no_europe"].strip():
            refuse.append('--no-europe needs a reason: --no-europe "<why this is not a Europe application>"')
        else:
            notes.append(f"Europe checks switched off: {o['no_europe']}")
        europe = False
    if europe:
        notes.append("Europe application: Europe checks apply")

    if o["resume"] is None:
        if o["no_resume"] is None:
            refuse.append('no resume given. Pass --resume <the exact PDF you will upload>, or --no-resume "<why>" '
                          "when the form has no resume field")
        elif not o["no_resume"].strip():
            refuse.append('--no-resume needs a reason: --no-resume "<why the form takes no resume>"')
        else:
            notes.append(f"no resume: {o['no_resume']}")
    else:
        path = os.path.abspath(os.path.expanduser(o["resume"]))
        if not os.path.isfile(path):
            refuse.append(f"resume not found: {o['resume']}")
        else:
            pages, text, via = read_pdf(path)
            notes.append(f"resume: {path} ({', '.join(via) or 'unreadable'})")
            want = int(rules.get("max_pages", 1))
            if pages is None:
                warn.append("could not count the resume's pages; open it and check it is one page")
            elif pages != want:
                refuse.append(f"resume is {pages} pages; it must be exactly {want}")
            for base in rules.get("base_dirs", ["resumes/base"]):
                b = os.path.abspath(os.path.join(ROOT, base))
                if path.startswith(b + os.sep):
                    warn.append(f"this is a base resume ({base}), not one tailored to this posting")
            if text is None:
                warn.append("could not read the resume's text, so its content checks were skipped; open it and check by eye")
            else:
                flat = " ".join(text.split())
                for r in rules.get("require", []):
                    if not re.search(r["pattern"], flat, re.I):
                        refuse.append(f"resume text lacks /{r['pattern']}/: {r.get('why', '')}".rstrip(": "))
                if europe:
                    for r in rules.get("europe_require", []):
                        if not re.search(r["pattern"], flat, re.I):
                            refuse.append(f"Europe application, but the resume text lacks /{r['pattern']}/: "
                                          f"{r.get('why', '')}".rstrip(": "))
    reminders = list(rules.get("reminders", [])) + (list(rules.get("europe_reminders", [])) if europe else [])
    return refuse, warn, notes, reminders


def report(argv):
    """Print the checklist; return 0 (pass) or 2 (refused)."""
    refuse, warn, notes, reminders = check(argv)
    print("PRESUBMIT CHECKLIST")
    for n in notes:
        print("  · " + n)
    for w in warn:
        print("  WARNING: " + w)
    for r in refuse:
        print("  FAIL: " + r)
    if reminders:
        print("Verify on the form itself before showing it:")
        for r in reminders:
            print("  [ ] " + r)
    print("RESULT: " + ("REFUSED, fix the FAIL lines and run it again" if refuse else "pass"))
    return 2 if refuse else 0


if __name__ == "__main__":
    sys.exit(report(sys.argv[1:]))
