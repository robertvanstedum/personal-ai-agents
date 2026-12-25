# Local lab. Uses its own Docker VM so nothing shares a runtime with MiniMoi.
PROFILE ?= machine-signals
DOCKER   = DOCKER_HOST=unix://$(HOME)/.colima/$(PROFILE)/docker.sock docker
TOPICS   = $(DOCKER) exec machine-signals-kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092
GROUPS_  = $(DOCKER) exec machine-signals-kafka /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server localhost:9092
PY       = .venv/bin/python

.PHONY: vm up topics venv emulate alerts lag down stop-vm slice1-venv slice1-up slice1-down slice1-test slice1-probes slice1-realtime slice1-latency ms

# ---- Slice 1: fault to notification, local only (PostgreSQL beside the Kafka 3.9.1 broker) ----
COMPOSE1 = $(DOCKER) compose -f docker-compose.yml -f docker-compose.slice1.yml
MS       = PYTHONPATH=slice1 $(PY) -m ms


vm:
	env -u DOCKER_HOST colima start $(PROFILE) --cpu 2 --memory 4 --disk 20 --activate=false

up: vm
	$(DOCKER) compose up -d
	@for i in $$(seq 1 30); do $(TOPICS) --list >/dev/null 2>&1 && break; sleep 2; done
	$(TOPICS) --create --if-not-exists --topic machine-events --partitions 3
	$(TOPICS) --create --if-not-exists --topic alerts-dlq --partitions 1

topics:
	$(TOPICS) --describe

venv:
	python3 -m venv .venv
	.venv/bin/pip install -q -r lab/requirements.txt

emulate:
	$(PY) lab/emulator.py --machines 20 --rate 5

alerts:
	$(PY) lab/alert_consumer.py --name A

lag:
	$(GROUPS_) --describe --group alerts

down:
	$(DOCKER) compose down

stop-vm:
	env -u DOCKER_HOST colima stop $(PROFILE)

slice1-venv:
	python3 -m venv .venv
	.venv/bin/pip install -q -r slice1/requirements.txt

# One command up. Starts the dedicated VM, Kafka and PostgreSQL; waits until both answer.
slice1-up: vm
	$(COMPOSE1) up -d
	PYTHONPATH=slice1 $(PY) -m ms.infra wait

# One command down. Stops the containers (the legacy lab broker's topics are not deleted).
slice1-down:
	$(COMPOSE1) stop

# Run every scenario against its expected ledger; evidence goes to evidence/slice1.
slice1-test:
	$(MS) run all --out evidence/slice1

# Codex's independent probes (D-27), adopted into the regression suite; each one resets the lab.
slice1-probes:
	PYTHONPATH=slice1 $(PY) slice1/tests/codex_probes.py
	PYTHONPATH=slice1 $(PY) slice1/tests/notification_boundaries.py

# T-21: demo profile on the real clock (artificial short times), three scenarios, about 5 minutes.
slice1-realtime:
	$(MS) realtime all --out evidence/slice1

# T-01 at real speed: 1,000 critical reports at 5 per second (about 200 seconds).
slice1-latency:
	$(MS) latency --samples 1000 --rate 5 --out evidence/slice1

# Any command: make ms ARGS="emit --at 14:02"
ms:
	$(MS) $(ARGS)
