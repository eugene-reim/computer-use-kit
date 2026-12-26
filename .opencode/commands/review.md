---
description: Review an exact base..head commit range with the reviewer subagent
agent: reviewer
subagent: true
---

Review `$ARGUMENTS` as an exact `base..head` commit range. If the argument is
not a commit range, ask for the base and head before reviewing; do not infer a
range from the working tree.

Inspect the exact diff, relevant tests and documentation. Report findings in
severity order: Critical, Important, Minor, with file and line references and
evidence. End with exactly one project verdict line:

`Ready to merge: Yes`
`Ready to merge: With fixes`
`Ready to merge: No`

Do not review your own implementation, do not modify the repository and do not
commit, push or merge.
