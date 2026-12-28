---
name: sidequest-review
description: Review a teammate's open PR. Read the ticket and diff, always check it locally and on its review app, then draft review comments for approval. Use when the user says review PR 123, code review APP-123 or pick easy PRs to review.
---

# Review a teammate's PR

Follow `{{SIDEQUEST_HOME}}/agents/RULES.md`. This is review only: never edit, commit to,
push or merge the author's branch, and never post without approval.

1. Read the ticket, its acceptance criteria and comments, then the PR body, checks,
   existing reviews and inline threads. Do not repeat a point somebody already raised.
   Collect the context you were not part of: linked tickets, the ticket folder's
   questions.md and meetings.md, and the team chat (read-only, as RULES.md says). Note
   each decision that explains a choice in the PR.
2. Work in a separate detached review worktree, never in a ticket's worktree or the main
   checkout. `sidequest crew --review APP-123` already made one (`review-APP-123`). When it
   is not at the PR's newest commit, fetch `pull/N/head` and check that commit out
   detached. Merge the base branch into it locally, so you test what would land. Several
   PRs on one ticket: check them one at a time. Read the diff before you run anything.
   Stop and ask before running a PR with migrations against a shared database, or a PR
   from a fork.
3. Read every hunk in its surrounding code: correctness against each criterion, edge
   cases, permissions, queries, error handling, and specs that prove the behavior.
4. Always test locally, even when CI is green. A review without this step is unfinished.
   - Book the shared app first when one is listed under Project commands. Release it
     when you finish, also after a failure.
   - Run the related tests under Project commands on the PR code.
   - Run the PR's new tests against the base code. They must fail there; a test that
     passes on both proves nothing about the change.
   - For a screen change, open the screen in the local app and check each criterion.
   - Try to reproduce each suspected bug.
   If something cannot run locally, say what and why. Never report it as tested.
5. Check the review app too. Run `{{SIDEQUEST_DATA}} review-app --pr N --json`. When it is
   Web up, check the same criteria there with the dedicated review login, as
   sidequest-qa-review-app says. Compare the result with the local one. When there is no
   review app or no login, continue and write that gap in the report.
6. Double-check every finding before you write it down. Read the code again, reproduce it
   on the PR code, and check whether the base code does the same (then the PR did not
   cause it). Then look for a reason you may have missed: we may not have been part of the
   conversation where it was decided. Sort each finding:
   - Defect: you reproduced it, and no ticket, thread, chat or commit explains it.
   - Question: you could not prove it, or the intent is not clear. Say what you checked
     and which context is missing. Never word a question as a defect.
   - Drop it when the context explains it.
7. Save the report as code-review.md in the ticket's folder, outside the repository:
   commit reviewed, commands and results, local and review-app result for each criterion,
   findings by severity with file, line and evidence, the context you searched, and a
   verdict (approve, comment or request changes). Only a defect can request changes.
8. Draft the comments as the user: short, specific and kind, with the failing input, the
   expected result and enough context for the author to follow. Show the verdict and
   drafts, then wait. Post only what the user approves; approving a PR on GitHub needs
   its own yes. Name the review worktree; the user removes it when it is no longer needed.
