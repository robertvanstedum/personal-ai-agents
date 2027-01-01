```
Initiative:   INIT-2026-0026 · MiniMoi 1.3
Serves:       GitHub issue 1062
Purpose:      The exact change to Master Craftsman's production policy that lets him use the working-files lookup and read more in one message
Departs:      None
Supersedes:   None
Status:       section 1 approved by the owner on 1 January 2027 and built; sections 2 and 3 stay proposals · Claude Code
```

# Proposed change to Master Craftsman's production policy

**1 January 2027.** The owner allowed Master Craftsman to read the working files in production: "Yes, allow reading". The policy file
now has the rule of section 1, with ten lookups per message instead of five ("Yes, raise it"), and nothing else new: revision `mc-prod-20270101-working-files`, 70 rules, digest
`f7736e63b483db80f2ebe582f89385d2f7906ea62b3d4d72502cc279316fa584`. The raised read counts of sections 2 and 3 are not in it.
The steps on the host are those of section 5. The text below is the proposal as it was written.

`services/mc_operations/policy/mc-policy.prod.json` is unchanged: revision `mc-prod-20261228-curator`, 69 rules, digest
`9213840f5927730e67efccf6b38a34e9422713cf2d1e770b812f64b3f18beace`. A new digest needs the owner's own words on the host.

## 1. Add the working-files lookup

Append to `rules`. It is the row that `mc-policy.example.json` already has.

```json
{
  "capability": "planning.harbor.lookup",
  "version": 1,
  "actors": ["mc"],
  "origins": ["owner_turn"],
  "tier": 1,
  "approval": "none",
  "source_requirement": "current_owner_turn",
  "handler": "shared_lookup_v1",
  "verify": null,
  "undo": null,
  "egress": "none",
  "max_operations_per_turn": 5
}
```

It only reads. It also needs the host's switch (`MINIMOI_WORKING_VIEW`), the private copy and the owner's grant. Without them
the tool refuses.

## 2. Raise two GitHub read counts from 10 to 15

In the rules with handler `github_read_v1` (`github.issues.read`) and `github_get_v1` (`github.repo.read`), set
`"max_operations_per_turn": 15`. Set the same in `mc-policy.example.json`: a test requires the `github_get_v1` rows to be equal.

## 3. Recommended: raise the planning read from 5 to 15

In the rule with handler `planning_read_v1`, set `"max_operations_per_turn": 15`. A 122 KB document has about 11 parts, so
with 5 he needs three messages from the owner to read it. This was not asked for; the owner decides.

## 4. Revision

Set `"revision": "mc-prod-20261230-working-files"`. The digest, computed from the file above with these changes only, the new
rule last:

| Change | Rules | Digest |
| --- | --- | --- |
| 1 and 2 | 70 | `1b652652b9ca863c9f099f187f6038406a12011604baf1b896c58be614c8640a` |
| 1, 2 and 3 | 70 | `6f1c3d07dc9b79ee1a23e622a7e209670fdd360ca085974db841ea7f52fc2da2` |

Tests that name the present revision or the number of rules change in the same commit: `test_agent_ask_tool.py`,
`test_open_card_tool.py`, `test_owner_telegram_tool.py` and `test_web_fetch_tool.py` in `tests/mc_tools/`, and
`tests/test_partner_curator_mc.py`.

## 5. Steps on the host

The policy file travels in Master Craftsman's own image.

1. Merge the change, then release that image by its tag.
2. `deploy_mc_container_ec2.sh deploy <mc-agent-vX.Y.Z>` puts the new policy file in place. **From this moment the approval on
   the host is for the old digest, so every tool of Master Craftsman is refused.** Do step 4 at once.
3. Compare the digest on the host with the table:
   `docker exec minimoi-portal python3 -m core.mc_tools.policy digest /run/secrets/mc/mc-policy.prod.json`
4. `deploy_mc_container_ec2.sh approve-policy "<the owner's exact words>"`. It writes the approval for the digest on the host
   and checks the pair. Only the owner's words go in.
5. `docker exec minimoi-portal python3 -m minimoi_portal.guild_ui.mc_tools_wiring activate-policy`. Without it, the next tool
   call puts the policy in force and is itself refused.

A turn that is live during steps 2 to 5 loses its tools. Do it when none is running.

**The way back:** deploy the earlier image, which brings the earlier policy file, then `approve-policy` for it again.
