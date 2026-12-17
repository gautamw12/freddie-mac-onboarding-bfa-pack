PY ?= python
.PHONY: all sample load test pack clean

all: sample load test pack

sample:
	$(PY) -m p3_bfa_pack.onboarding.make_sample

load:
	$(PY) -m p3_bfa_pack.onboarding.pipeline

test:
	$(PY) -m pytest -q

pack:
	$(PY) -m p3_bfa_pack.build_pack

clean:
	rm -rf data/freddie_sample out/*.duckdb
