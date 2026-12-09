---
description: Tailor a resume for a job posting URL or freeform details, open it in the live resume editor, and log it to applications.md
---

The user gives a job-posting URL, pasted JD text, or just freeform details
(company, role, what to emphasize) as: $ARGUMENTS

Run this pipeline:

1. **Get the target.** If it's a URL, WebFetch it (fall back to `curl -sL`).
   Extract: company, exact role title, location, cycle/season, required
   qualifications, preferred qualifications, any short-answer/essay questions.
   If it's freeform details, use those; ask only if company/role is missing.

2. **Load context.** Read `resumes/PROFILE.md` first: it is the master bullet
   bank (every bullet Alex has ever used, tagged ✅/🟡/⚠️/⛔, plus open
   questions and the base-picking table). Then read `applications.md`
   (integrity issues at top are binding). Dip into `career-history.md` only for
   firm-specific intel or voice samples. Style rules (non-negotiable): no
   em-dashes, no "this, not that" constructions, every bullet exactly 1 or
   exactly 2 rendered lines, human voice. NEVER fabricate metrics or claims;
   if a preferred qualification is almost-true, tell Alex the small task that
   would make it true instead of writing it. Never name the classified radar program,
   its program office, or classified details: "naval radars" + generic radar theory only.

3. **Pick the base** per the table in PROFILE.md: `resumes/base/swe.tex`
   (SWE / AI / quant) or `resumes/base/defense.tex` (gov / defense / FDSE /
   cyber). These are the current source of truth (Overleaf is retired).

4. **Tailor with minimal targeted edits**: reorder/bold/swap bullets from the
   bank rather than rewrite. Cover every preferred qualification that is
   truthfully claimable and **bold** those phrases. Apply the header rule
   (clearance line only for defense/gov). Save as
   `resumes/out/<Company>/Epstein_Alexander_<Company>_<Role>.tex`; never
   overwrite a base.

5. **Compile and open it in the editor.** `preview_start` with name
   `resume-editor` (server: `resumes/editor/server.py`, port 4417), then
   navigate to `http://localhost:4417/?f=out/<Company>/<file>.tex`. The editor
   compiles with tectonic and shows: page count, ≈lines free, and an issues
   panel (LaTeX errors, overfull lines, bullets that wrap to 3 lines or leave a
   short/blank 2nd line, em-dashes, bare `& # _ %`, Scikit-learn / Group
   Policy / Children's Healthcare of Atlanta, classified program names, invented momentum
   numbers). Read the panel (`get_page_text` on `#probs` or a screenshot) and
   fix everything until it is **1 page with no red issues** before handing off.

6. **Report a coverage table:** each JD requirement/preferred qual → where the
   resume now addresses it, or "gap (honest)" / "gap (30-min task would fix)".

7. **Draft any short-answer/essay questions** in Alex's voice (see
   `writing-style.md` and `voice-samples.md`). Show as drafts for his edit;
   never auto-submit prose.

8. **Log it:** add/update the entry in `applications.md` with status
   `prepared`, the resume filename, the date, and any deadline found in the
   JD. When Alex later says "sent"/"applied", flip the status to `applied`.

9. **Hand off:** the resume is already open in the editor pane. Alex tweaks it
   there directly (autosaves + recompiles in ~2 s; click any PDF line to jump
   to its source). If he asks Claude for a change instead, edit the same .tex
   on disk; the editor reloads it live. Never overwrite his in-editor edits;
   re-read the file before editing. "Show PDF in Finder" gives him the file to
   upload.
