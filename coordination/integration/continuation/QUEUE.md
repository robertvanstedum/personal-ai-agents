# MC staging queue drill

Run from /opt/minimoi-staging with python3 queue_trial.py --synthetic-owner. Use a quiet UAT owner with no open MC tabs dispatching waiting turns. A verified Dev release is required. Never run against a production host. Only the ordinary owner HTTP interfaces are used.

Open a disposable conversation, start one synthetic read-only reply, then keep another owner note and queue its turn while the first is running. Verify the first is still active and the second appears once. Replay only the enqueue request with the same IDs to simulate lost acknowledgement. Reopen the session view and chat after the first answer. Dispatch the second only if the ledger shows that exact waiting entry at the head and no pause. Confirm both replies and ordered ledger outcomes, then check that another dispatch attempt is refused and the ledger stays unchanged.

Two short model turns are expected. A duplicate dispatch is tested only after confirmed completion. The proof concerns portal ledger records and chat replies, not provider billing. On transport uncertainty, pause, unexpected owner work or failure, inspect the printed IDs against the ledger and saved chat. Do not blindly rerun, clear a pause or dispatch anything else. If the first turn completes too quickly the script still drains the confirmed synthetic item and reports overlap unproven.
