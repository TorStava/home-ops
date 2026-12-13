# App pin cleanup

When the pin producer opens a PR for Slektly, Afterword or Turvis, it should
apply the `app-pin` label. The workflow checks for that label and the
same-repository branch format `chore/pin-<app>-<sha>` on both the new pin and
each older pin. The label is reserved for automated pins because the producer
can share an account with human contributors.

The newest open, non-draft pin for the app supersedes older eligible pins.
Each closure gets a comment referencing the newer PR. Older pins with
`hold`, `blocked` or `needs-tor` stay open. Drafts, fork PRs, unlabeled PRs
and Renovate PRs are excluded.

After merge, confirm Label Sync created `app-pin`, then configure the
external pin producer to apply it to every automated pin. Existing unlabeled
pins stay open unless the producer marks them. The workflow also runs when
the label is added after opening or when a draft is marked ready.

To preview pending closures, manually run **App Pin Cleanup** with an open,
labeled pin PR number. The run logs each proposed closure and makes no PR
changes. Run the fixture locally with
`python3 -m pytest -q scripts/tests/test_app_pin_cleanup.py` (requires Node.js
and PyYAML).
