# Lab secret access (draft, not applied)

Spec rule R3 (INIT-2026-0026): access policy keeps the lab from reading another instance's secrets even when configuration is wrong. `lab-secrets-policy.DRAFT.json` is the policy; the owner applies it. Nothing here touches AWS.

**Caveat to settle before it helps.** Containers on the one staging host share the host's instance role through the instance metadata service. A deny attached to a lab-only identity does not stop a lab container from using the host role. Either the lab containers get their own credentials (an identity that holds only this policy, and the host role is not reachable from them: metadata hop limit of 1 or a block), or the separation rests on the resolver alone (rules R1, R2), which is what this change provides. R3 is not shown until that is settled; showing P8 needs a test against a real policy by the owner's decision.
