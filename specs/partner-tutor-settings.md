```
Initiative:   INIT-2026-0036 MiniMoi 1.5 and INIT-2026-0037 MiniMoi 1.4
Serves:       CONTRACT_1_4_1_5_STOP_NOTE_AND_SOURCE_QUESTION_v0.1_2026-12-27.md §7
Purpose:      Allow an isolated tutor process to build its signed connections from a private folder.
Departs:      Nothing
Supersedes:   None
Status:       draft · Codex · 27 December 2026
```

# Private tutor settings

Each tutor main entry point uses its injected PARTNER_TUTOR settings if present. Otherwise MINIMOI_TUTOR_DIR selects its own private folder. Without it the specialist pages start as before. Invalid settings or missing dependencies leave the signed service off. No restart confirmation is inferred. No live service is enabled by this change.

The folder must be absolute, outside the tutor data and free of symlink components. Only its owner should be able to read it. Use mode 0700 for the folder and 0600 for tutor.json. The following synthetic example illustrates the required fields. Set the installation from the names registry, the model from claude, openai or grok, and the two ports from the actual private hosts. MINIMOI_ENV must agree with the file and be staging or dev.

```json
{"language":"german","installation":"production","environment":"staging","owner_id":71,"model":"claude","hosts":{"cos":["127.0.0.1",8769],"mc":["127.0.0.1",5001]}}
```

The installation name in this example is the existing registry word across environments. Production as a runtime environment is refused. The other tutor uses portuguese. The folder is the existing provisioning root for this tutor's receivers, rights and source-callers only. Never mount partner secrets or the other tutor's files. The existing receiver lock and rights store require writable private state. Host names are limited to the respective private service names, with or without the minimoi- prefix, or loopback.

The loader checks both source clients against the owner, domain and environment. The signed conversation and asking turn must match the selected turns, work reference and operation for a save. The local Stop list and current rights check still apply. An explicit correction uses the tutor's native review router. Tests replace the provider. No external model or private data is needed to run the checks.
