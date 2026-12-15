# Package 43 · Bounded evidence worker

## Boundary

Given one already authorized assignment, run cheap local checks before anyone relies on a claim. The owner of the assignment remains accountable after delegation. The host authenticates the lead, validates grants and transfer approvals, retrieves the permitted revisions and supplies participants from trusted configuration. A chat message, actor label, printed code or file cannot confer authority. The native route remains the authority for custody. This worker's private SQLite file is a checkpoint for deterministic computation within a single host and permission scope. It has no outbound adapter, shell, model, arbitrary callback or publication capability.

## Agreement

The host provides the exact UTF-8 text, edition, byte count and lowercase SHA-256 receipt separately from each claim. Reject a missing, revoked, ambiguous, changed or truncated citation. Compare the exact quoted text and asserted value, validate release identifiers, identify duplicate claims and retain conflicts across revisions. A newer assertion alone cannot overturn older evidence. A mechanical match is not an interpretation or permission to deploy. A separate reviewer must challenge the conclusion. Insufficient information and worker failure remain unknown. Never return source text in the operations history.

Before any pickup, record the run ID, lead, objective, eligible worker identities, scoped grant references, limits and assignments. Each assignment bounds its own claim list. Different workers can make progress concurrently. Pin scoped inputs on first pickup. Reject changed inputs on retry. Record one logical pickup. After a lease expires, allow the same actor to resume only the same read-only computation, with a new generation. Fence late results. Record attempt use separately from the single charge for completed work. An interrupted attempt consumes call capacity. Warn at low reserve. Block work before it would exceed call, budget, grant, retry or time limits.

A stop prevents further completion, including results already in flight. No silent substitute, reset or replay. An operator may propose a new worker before pickup. Record the lead's stated decision and validated, unexpired, assignment-specific grant before that worker can claim. A proposal cannot take custody. Hold a disputed or interrupted assignment for investigation when no authorized recovery remains.

Recover a lost commit acknowledgement by reading the existing receipt. A repeated run ID must describe the same plan. Reconstruct state, scoped references, grant IDs, performer, cost and chronology by run ID. Give each event a stable reference and check the event chain and checkpoint on read. The host decides who can inspect it. A hash chain detects inconsistency, not a hostile rewrite of the entire database.

## Acceptance

Use a synthetic transcript, prior release, signed-off receipt and conflicting assertion. Compare an ordinary run, an interrupted one with unrelated progress, a revoked source, a grant expiry, a verifier failure and an authorized substitution. Test parallel pickup and replay, stop during work, late results, costs, retry exhaustion, bad citations and changed inputs. A clean run must not start an agent session or send anything.

## Using the skill

Supply an absolute private filename in a trusted directory, with one distinct file per permission scope. The host must restrict local access, construct actor and grant fields from authenticated state, renew access checks before each pass and invoke stop on withdrawal. The file does not grant its holder a seat on the native coordination route. Never expose the Python methods as an unguarded HTTP endpoint.

```python
from core.partner_work import PartnerWork

worker = PartnerWork(private_file)
worker.start(run_id="review-1", lead="cos", objective="Compare the reported release with its receipt",
             assignments=[dict(id="check", actor="python-check", grant=grant_id,
                               claim_ids=["release"], expires=grant_expiry_epoch)],
             timeout_s=600, lease_s=30, max_calls=2, max_attempts=2, budget_micros=0)
status = worker.work(run_id="review-1", artifacts=authorized_artifacts, claims=selected_claims)
history = worker.projection("review-1")
```

Each artifact has id, revision, text, bytes and sha256. Optional revoked, available and truncated flags must agree with authorized access to all bytes. Use an integer or opaque token for the exact edition. A claim has id, subject, value, artifact_id and revision. The value must occur as a complete literal in the supplied quote, or in the text when no quote is provided. Optional digest pins the cited edition. Optional release identifies a 7–64 digit hexadecimal identifier that must occur as a complete token. Use the same subject for competing claims about the same fact. Use distinct subjects for public base revision and private overlay revision. No date inference, paraphrase matching or semantic entailment is performed.

A pass uses up to four threads, 16 assignments and 512 total assigned checks. Input limits are 64 documents of at most 256 KiB each, 256 claims and an 8 MiB canonical JSON envelope. A worker gets only its own claims and corresponding editions. A second deterministic comparison checks fingerprints across task boundaries. It cannot evaluate intent. The final human or agent reviewer must still interpret the text. Treat verified as evidence consistency within the declared scope. A contested result includes a contradiction or an invalid assertion. Unknown includes missing proof, revocation, interruption or failed computation. Look at every issue even when the aggregate is unknown.

Call work again on a host tick with identical ordered inputs to resume. The host owns scheduling and stops calling once all tasks are completed or held. No process is spawned. Expiry is enforced at admission and return. There is no guarantee of interrupting local CPU work mid-instruction. A stale return never closes the task. A deadline crossed in the absence of a host is applied at the next pass. The lead may propose one replacement per task before pickup. Pass its exact proposal reference to transfer only after validating the replacement grant. Stop and inspect before any new plan.

cost_micros is an integer internal price specified per completed check. It defaults to zero for the offline skill. An unknown proposed price is refused. The ledger cannot measure external model costs and reports them as null. The low_reserve event precedes the last allowed call or the 80 percent spend threshold. The caller presents these notices. This module sends no alerts to external channels.

## Repeatable checks

Run `python3 -B -m unittest discover -s tests/partner_work` from the source root. In a temporary directory, `core.partner_work.drill(new_absolute_path)` creates a private synthetic database. Reopen it with PartnerWork and inspect any case with projection. The clock and charges in this exercise are simulated. The deliberately contested normal case is separate from the corrected clean case. No fixture grant or example ID has live authority.
