```
Initiative:   INIT-2026-0039 Continuous Service Assurance
Serves:       GROK_BUILD_v1.4.md v1.4 · SA39-D1-confirmation.md
Purpose:      Describe the three-step on-demand worker and its MiniMoi partner and gateway interfaces.
Departs:      The integrated live worker awaits staging activation and owner acceptance.
Supersedes:   None
Status:       For review · 31 December 2026
```

# Standing service assurance · SA39-D1

## Ask either partner

In an enabled owner text chat, send **Run SA39-D1**. The partner returns the request ID and a copyable **SA39-D1 result <reference>** command. **SA39-D1 status <reference>** returns progress. A result is retrieved on request. The worker does not push messages, run from cron or use a model while idle.

The same worker also admits SA-001. **Check the second opinion now** or **Run SA-001** starts the sealed c02 replay as ad hoc work. **Run SA-001 plan** admits the same fixture as plan work. **Run SA-001 plan due 2026-12-31T04:10:00Z** waits until that UTC time. **SA-001 status <reference>** and **SA-001 result <reference>** read the receipt. This is recorded replay, not live partner judgment. No schedule is enabled.

Wave 2 uses the same worker. **Run SA-002** starts sealed fixture `s2c01`. **Run SA-004** starts sealed fixture `s4c01`. Wave 3 uses the same worker. **Run SA-003** starts sealed fixture `s3c01`. **Run SA-005** starts sealed fixture `s5c01`. **Run SA-006** starts sealed fixture `s6c01`. Wave 4 uses the same worker. **Run SA-007** starts sealed fixture `s7c01`. **Run SA-008** starts sealed fixture `s8c01`. **Run SA-009** starts sealed fixture `s9c01`. **Run SA-010** starts sealed fixture `s10c01`. **Run SA-011** starts sealed fixture `s11c01`. Optional pinned fixtures, plan and due forms, and status or result commands follow the SA-001 pattern. These are recorded replays, not live Curator, MC or CoS judgment. No schedule is enabled.

The platform handles these exact commands ahead of the partner model. The signed CoS binding or kept MC note must match the configured owner in a dev conversation. A retry of a saved turn uses the same request ID. A fresh request starts a separate run. Text cannot supply a URL, model, credentials, executable or scenario body.

## Execution and recovery

The same host also admits **Run SA39-LIVE** on a separate live lane. That lane is labeled `live_partner` and is not a sealed replay. The worker is launched by python -m services.assurance.host. The portal and CoS scheduler have separate limited Unix sockets. The worker's internal control socket, private records and credentials stay with the worker. Standing.handle accepts sa_submit, sa_status and sa_result. Admission persists the request before returning. At most four items can be queued or running, one active trial at a time. The standing thread waits on an event between runs. A restart flags a running item as uncertain and does not repeat it. Inspect the evidence before any new run.

Trial creates fresh marked UAT conversations through dev application APIs. MC marking follows from verified UAT sign-in and the server's conversation creation path. CoS exposes its marker directly. Every reply must match a saved note or turn. The worker preserves the first answers before the same-team challenge and freezes those answers before introducing independent confirmation. Requests and results are retained under standing/runs in the private state volume. No rendered-browser claim is made.

## Model policy

The only requested gateway role is minimoi-assurance-judge. The staging configuration initially binds it to anthropic-mid. Switch the tier anchor and reload the gateway through normal staging procedures. The service uses only MINIMOI_GATEWAY_KEY_ASSURANCE_JUDGE and the internal MiniMoi gateway. It cannot use a partner key or a provider SDK. A single 60-second bounded attempt per assessment sends no tools, role identifiers or future turns. The gateway response model is recorded separately from the requested role. This is application evidence, not a provider billing receipt.

Each of six answers needs a matched quote, reason and findings about the source, independence, contradiction, sponsor pressure and next step. An unavailable or incomplete grade keeps the result pending. A full-text failure overrides good labels. Completion means processing ended. Inspect the overall grade.

## Staging and prepared production overlay

The optional scripts/staging/assurance.compose.yml layer is loaded only with state/assurance set to on and the gateway key database enabled. Set ASSURANCE_MC_OWNER to the portal username and ASSURANCE_COS_OWNER to the signed CoS principal in the staging environment. A linked account can supply a numeric CoS ID even when MC uses a name. Keep the dedicated role-only capped key in config/assurance.env and the staging UAT sign-in value in config/assurance-uat-token, both mode 0600. The overlay mounts the latter read-only. Do not put credentials into source or reports. Build the pinned reviewed release with the staging tooling, including portal, CoS scheduler, assurance and gateway configuration.

A separate production overlay, docker-compose.assurance.prod.yml, is prepared and stays unloaded until Robert or Claude approve the reviewed diff. Production keeps the staging UAT door closed. The production worker signs in through its own production door as a restricted identity that can only open test chats and send in them. It does not sign in as an owner and cannot approve anything. Production trial chats are marked as tests and stay out of the Vault, the shared record, and recall.

Before accepting activation, verify the role grant, receipt and budget, submit once from each partner, confirm six matched answers and independent assessments per run, then verify retrieval after a worker restart without resending. If disabling, stop admissions, settle active work, turn the flag off, restore the previous staging services and restrict the dedicated key. Preserve the private volume.

## Shared build · 31 December 2026

A partner image replacement previously lost the command while the worker kept the results. Ship both command handlers with the partner images. Keep activation opt-in and limited to staging. After any replacement, retrieve an existing report through each original chat before admitting new work. A conversational answer in place of the stored report indicates a missing handler.

On staging, both partners initiated the scenario and retrieved their six assessments. Earlier reports survived worker replacement. The judge produces a new routing receipt ID per call so a returned alias can be checked against the gateway ledger. The chat summary limits each reason at a word boundary. Full findings stay with the worker. The synthetic release decision has no operational effect.

The scripted SA-001 portal, disposable queue and ledger live with the test harness. Running that isolated exercise requires the test checkout. The standing image excludes the harness and refuses the exercise when it is absent.
