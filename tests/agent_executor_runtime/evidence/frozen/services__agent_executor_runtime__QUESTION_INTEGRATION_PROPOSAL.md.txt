# Dependent runtime question integration — proposal, not activated

Base runtime remains fail-closed for canonical waiting tasks. The bridge contract
is at `_working/init0024-job-start/_working/owner-question-parking/INTEGRATION_CONTRACT.md`.

1. Add a concrete method on LaunchAuthority to discover a canonical question
   hold for the exact retained intent. Discovery uses the installed bridge and
   unique admission mapping, never caller question/task paths. Ordinary permit
   failure is not evidence of a question. Generic cancellation, revocation,
   clock uncertainty, or unavailable bridge still follows containment/hold.
2. In HostRuntime._run_container, before converting loss of authority into an
   interrupted result, resolve that typed question context. Terminate the exact
   existing session with authority reason. A concrete readback adapter must
   inspect the original operator Store, original launch/container IDs, terminal
   sequence, physical descendant/ambiguity evidence, and measured minutes.
   The bridge receives this typed readback, never a synthetic Observation dict.
3. Call Store.park_question with the canonical operation ID and concrete
   readback. Preserve the original local files. Only a committed, independently
   read-back park receipt binding intent/generation/observation/usage may append
   a local question_parked journal record and clear the owned execution slot.
   Do not use result(), retry(), or ordinary final-result reconciliation. Lost
   acknowledgments replay/read the same operation, never settle usage twice.
4. Controller startup recovery checks a retained pending park operation before
   normal result recovery. Unknown containment or missing receipt retains the
   owned slot. A committed receipt lets recovery finish local closure exactly
   once even after the original execution authority expires.
5. Resume must expose a concrete immutable Continuation readback only after
   canonical ACK, activation, and a fresh current-generation claim. LaunchAuthority
   validates its prepare receipt, source operation, selected answer bytes/digest,
   intent digest, generation/fence, and existing grant/reservation against current
   checked admission. Original brief/card subject remain separately verified.
6. Add qualified continuation framing to launch-intent generation and compare
   the identical derived bytes in LaunchAuthority. Framing is fixed and digest
   bound, with bounded exact UTF-8 bytes, never arbitrary host prompt additions.
   The retained runtime configuration and live qualification must explicitly
   cover this capability before activation can succeed. A new generation makes
   a new physical allocation only after ordinary fresh claim. Prior uncertain
   dispatched effects prohibit it.

## Interfaces needed before implementation

The current contract describes semantics but not importable concrete classes:
- canonical hold discovery method and typed context fields;
- concrete original-operator reader constructor/read signature and observation
  fields (including distinction between terminal evidence and current physical
  cgroup readback after cleanup);
- park receipt schema/typed return and read_question_operation discriminants;
- Continuation serialization, byte cap/encoding, generation and qualification
  capability discriminator;
- pending-question admissions snapshot and activated-fence lookup API.

The runtime lane must not invent these in parallel with their owners. The
bridge/admission owners must also provide the exact check that denies activation
when continuation-capable runtime qualification is absent.

## Required verification

Actual PG plus canonical Journal tests: hold versus cancellation; wrong operation,
intent, launch, container ID, boot or receipt; missing/unknown descendant evidence;
lost park acknowledgment; crash before/after local closure; usage once; answer
changed between prepare and activation; wrong selected bytes; no continuation
capability; revoked session/grant; expired deadline; uncertain effects; new claim
uses new generation while preserving original grant/effect/reservation IDs.
Synthetic physical seams remain labelled; staging must independently prove the
real two-container stop, original cgroup emptiness, and answer-to-new-launch path.
