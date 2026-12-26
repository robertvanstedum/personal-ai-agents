# Prototype Lab: Machine Signals

| | |
|---|---|
| Id | `project-machine-signals` |
| Initiative | INIT-2026-0032 (planning repository, private) |
| Purpose | Alerts and notifications for connected heavy equipment: stub events, Kafka, notifications and stored actions |
| Status | **Paused** (25 Dec 2026). Slice 1, fault to notification, is built and runs locally ([slice1/README.md](slice1/README.md)); it is not yet accepted. Later slices are not started. Nothing is created on AWS until `scripts/lab.sh apply` is run and confirmed |
| Data | Invented and synthetic only |

## Layout

```
project.yaml                 manifest
docker-compose.yml           one local Kafka broker
Makefile                     local lab commands
lab/                         emulator, alert consumer, eight lessons, the lab container
infra/cloudformation/        one stack per setup step, deletable; runs against the staging host
scripts/lab.sh               plan, apply, inspect and tear down the AWS steps
AWS_SETUP.md                 the step-by-step session
```

## Local lab

```bash
make up venv          # own Docker VM, one broker, topics, Python packages
make emulate          # terminal 2
make alerts           # terminal 3
make down
```

The eight lessons are in [lab/LESSONS.md](lab/LESSONS.md).

## AWS

See [AWS_SETUP.md](AWS_SETUP.md). Nothing billable starts without a typed `yes`.

## Language

Python. The Kafka concepts are the same from Scala; no Scala toolchain is set up. Add it if the specification calls for it.
