# Trial controller

This project is the controller for small jobs, one file each. Fixed software here decides what runs,
checks the result and keeps the record. No AI has a login to this project.

- Do not edit anything here by hand. A change arrives only as a newly reviewed version.
- `main` holds the controller. `ledger` holds the record of every run.
- Three keys are kept as secrets: one for the builder, one for the checker, and one that opens only the exchange
  project, where job packs arrive and results are left. None is in any file here.
- Only the owner starts a run, from the Actions tab.
- Every run ends with one notice to the owner. A rehearsal gives one for all its runs. Nothing here releases anything.
- The full description is in the review document `19-First-real-job-ready.md`.
