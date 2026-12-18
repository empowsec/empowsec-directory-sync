# GitHub Actions

Copy [directory-sync.yml](directory-sync.yml) to `.github/workflows/` of a **private** repository
that holds your `sync.yaml`, and add the secrets it lists. Scheduled workflows run on the default
branch. A failed run (any exit code other than 0) sends the usual GitHub notification.

Notes:

- Put the secrets in an environment (`directory-sync`) and, if you like, require a reviewer for it.
- The report artifact contains e-mail addresses; it is kept for 7 days. Remove the last step if you
  do not want it.
- With `state_file`, the state must survive between runs: keep it in `actions/cache` or skip the
  state file (people who were invited are then invited again on each run).
- GitHub may delay scheduled runs at busy times; that is harmless for a daily sync.
