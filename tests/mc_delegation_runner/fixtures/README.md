# Fixtures

- `installed_runner_64dc69e7.py`: the `runner.py` installed in both of the Mac's delegation runners on 9 Dec 2026
  (`~/minimoi-runtime/runner-{dev,prod}/bundle/core/mc_delegation_runner/runner.py`, sha256 64dc69e7…). It is main's
  runner from before direct publishing was closed, with the F4 fix of 7 Dec (`git hash-object`: 968bb929). It is in no
  commit, so `scripts/mc_host/install_builder_tests.sh` patches it and its test runs against this copy. Not collected.
