# Isolated native coordination install

The wheel has no dependency on a MiniMoi checkout or a particular agent framework. It exposes a Python client and a one-request JSON bridge. The database is the only long-running service in this build.

## Reproduce the demonstration

Use Python 3.11 or later with setuptools, pip, wheel and psycopg2-binary installed. Put PostgreSQL 16 tools on PATH. Run `bash tests/run.sh` from this folder as a normal user. This builds a wheel offline, installs it under a private temporary directory, creates a disposable socket-only PostgreSQL cluster, runs actual login roles, interrupts the database and checks recovery. Local trust is confined to this temporary cluster and private OS directory. The demonstration uses scripted approvals and no external destinations.

## Persistent Dev setup

1. Build with `python -m pip wheel --no-deps --wheel-dir dist .`. Install the wheel in each client environment. For the tested driver use psycopg2-binary 2.9.12.
2. Use a new dedicated UTF-8 PostgreSQL database. Configure a migration owner and five distinct authenticated login roles per trust boundary. Use no inherited privileges, role administration, database ownership, privileged memberships or shared service credentials. Do not recycle identities. Restrict connections at the database and host. Use separate OS identities and libpq service entries. A pool that authenticates every principal under the same login is incompatible.
3. Run the following once as the migration owner, using a private libpq service entry. The application must never receive that credential.

```python
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from native_coordination import install, grant_route

admin = "service=coord_owner"
install(admin)
route = uuid4()
grant_route(admin, route, "isolated-dev", "research", "approver1", "lead1", "planner1",
            "reviewer1", "verifier1", datetime.now(timezone.utc) + timedelta(days=7))
print(route)
```

4. Pass only the relevant service entry to each participant. For example run `echo '{"operation":"inbox"}' | PGSERVICE=reviewer1 python -m native_coordination`. Use the last id as the next request's after field. Restart from the beginning after each sweep. The lead watches all open work including held and expired items. A claimed item is still visible after reconnect. Read the work by ID to inspect its contents.
5. For a Python caller use `Client("service=lead1")`. See [the synthetic consumer](examples/review.py) for command shapes. Each body field is a string. For JSON apply requests include operation, work UUID, command UUID, revision, action and body. Generate a fresh command ID for each decision and persist the full request before sending. On timeout retry the same packet. A replay receipt describes the prior transition only. Read current state before proceeding. A stale revision requires a fresh decision. Never derive a new approval automatically.
6. A lead stops one assignment with action `stop` and a reason. To revoke a route as operator use `revoke_route(admin, route)`. A new grant needs a fresh route ID. Disable new admissions at the consumer before shutdown. Only the original database should resume its work. Keep restored copies offline until authority, revocations and work have been reconciled. An uncertain external effect must remain on hold. This version supports internal text reviews only.

## MiniMoi integration contract

The adapter is a separate consumer under `adapters/minimoi.py`. The wheel does not import MiniMoi. Set MINIMOI_CHECKOUT to a checkout containing the partnership contracts, token resolver and jsonschema dependencies to add the contract test to the standalone run. The test uses the real Bindings resolver with invented tokens and a synthetic conversation policy. It sends no external traffic.

- Configure the host with a ReviewRoute per principal, installation, scope and route. Each Seat has one dedicated client and an explicit action allowlist. Bind the human owner session to approval, CoS to lead, MC to coordination and distinct participants to review and verification. The service configuration and role credentials stay outside model context.
- On every call resolve a current host binding. The required permitted callback checks the current conversation, work, action, session, grant, tool policy and audience. Never substitute the test callback in a real environment. A missing permission denies. The host independently authenticates the conversation. Store its request UUID, route and command IDs before submission. Use the same IDs on transport failure.
- The adapter identifies work by route, request and conversation. Keep that route fixed for the whole case. Core substitution is tested on the direct client. The first adapter supports a single configured reviewer per route. Do not recreate a case on another route to simulate transfer.
- Register behind a disabled-by-default MiniMoi route. Avoid simultaneous publication to any legacy dispatcher. Return results to the original authorized conversation only. Do not log credentials, K codes or full brief content. Stop admissions before disconnecting. Keep existing authorized reads available for reconciliation.

## Local desk

After installing the wheel and driver, run demo/Start.command on macOS from a path without apostrophes or long socket names. The demo creates its own private PostgreSQL cluster in demo/private and binds the exercise to http://127.0.0.1:4344/. Open the URL and follow the role prompts. Recent case references are browser-local. Save the case URL to reopen after a restart. Stop the foreground HTTP process with Control-C and run demo/Start.command stop to stop the database. The app has no live user login. Anyone with access to this loopback endpoint can exercise simulated roles. Use synthetic content only on a private machine. The demo route expires after 90 days and each sample has a 24-hour deadline. Do not publish the private folder.

For the optional UI test, install Playwright with Google Chrome and run `python tests/browser.py` while the desk is running.
