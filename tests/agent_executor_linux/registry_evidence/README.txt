Registry candidate, 2026-12-04

MANIFEST.json pins the exact five source/test files for independent review.
frozen/*.txt are exact candidate bytes and deliberately do not match pytest's
test_*.py collection rule. Earlier adapter correction evidence is unchanged.

Final guarded command (cwd init0024-foundation-dev):
/Users/vanstedum/Projects/personal-ai-agents/venv/bin/python \
 /Users/vanstedum/Projects/personal-ai-agents/_working/tools/heavy_job.py \
 linux-engine registry-final -- \
 /Users/vanstedum/Projects/personal-ai-agents/venv/bin/python -m pytest -q \
 tests/agent_executor_linux/test_config.py \
 tests/agent_executor_linux/test_physical.py \
 tests/agent_executor_linux/test_adapter.py \
 tests/agent_executor_linux/test_registry.py \
 tests/agent_executor_linux/test_docker_api.py \
 --junitxml=tests/agent_executor_linux/registry_evidence/pytest.xml
Result: 94 passed in 2.83s. No Docker, AWS, provider or credential reads.
Do not recursively collect old adapter_evidence/followup/base snapshot copies.

metadata_timing_target.json is the relevant target HEAD1369815890 benchmark:
4855 tracked entries,4853 retained files,228270714 retained bytes,642 dirs,
largest8947211 bytes. Two explicitly declared prototype-lab symlink omissions
account for the missing65 Git blob bytes. Installer verifies actual local Git
archive/objects and retained content. Temporary installer trees were removed.
Seven actual retained-metadata passes:84–108ms; median100ms. Full install7.53s.
The mount proof seam is explicitly synthetic on macOS; NOT live qualification.
metadata_timing.json is a separate older primary-checkout benchmark and must
not be used to claim target repository coverage. Both record exact commits.

Outstanding physical qualification:
- Real readonly bind mount with exact mount/source identity and no submounts.
- Real dedicated fresh worker sign-in provenance; no owner-token copying.
- Real image/source closure provenance from the actual trusted build process.
- Full FilesystemRegistry.resolve including Store/source closures on staging,
  cold/warm and under expected load, within existing500ms/2s engine budgets.
- Persistent root-owned cgroupv2 role parents and original PID containment.
- Startup gate, host stream supervision and real end-to-end workload behavior.
No deployment or independent review is claimed by this candidate.
