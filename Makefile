# Ground segment shortcuts. Python 3.12 via uv. See CLAUDE.md.
PY      := .venv/bin/python
VENDOR  ?= $(HOME)/spacerace-vendor
PG_TEST_URL ?= postgresql+psycopg://postgres:pw@localhost:5432/postgres
PORT    ?= 8080

.PHONY: setup venv wheels test test-pg db run status docker-build docker-run clean

setup: venv wheels db            ## one-time: venv, offline wheels, local DB

venv:
	uv venv -q --python 3.12 --seed .venv
	$(PY) -m pip install -q -r requirements.txt

wheels:                          ## offline wheels for the laptop and the linux/amd64 image
	mkdir -p $(VENDOR)/mac $(VENDOR)/linux-amd64
	$(PY) -m pip download -q -d $(VENDOR)/mac -r requirements.txt
	$(PY) -m pip download -q -d $(VENDOR)/linux-amd64 -r requirements.txt --only-binary=:all: \
	  --implementation cp --python-version 3.12 \
	  --platform manylinux_2_28_x86_64 --platform manylinux_2_17_x86_64 --platform manylinux2014_x86_64
	mkdir -p wheels && rsync -a $(VENDOR)/linux-amd64/ ./wheels/

test:                            ## all tests on SQLite
	$(PY) -m pytest -q

test-pg:                         ## bootstrap gate on SQLite + Postgres
	PG_TEST_URL=$(PG_TEST_URL) $(PY) -m pytest -q tests/test_bootstrap.py

db:                              ## create tables + seed in DB_URL (default sqlite:///data/gs.db)
	$(PY) -m ground_segment.common

run:                             ## supervisor + six children, http://localhost:$(PORT)
	SUPERVISOR_PORT=$(PORT) GS_PID_DIR=/tmp/gs $(PY) -m ground_segment.supervisor

status:
	curl -s localhost:$(PORT)/healthz; echo; curl -s localhost:$(PORT)/status; echo

docker-build: wheels
	docker build --platform linux/amd64 -t ground-segment:dev .

docker-run:
	docker run --rm -p $(PORT):8080 --platform linux/amd64 -e DB_URL=sqlite:////data/gs.db -v gs-data:/data ground-segment:dev

clean:
	rm -rf data/ .pytest_cache
