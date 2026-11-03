PYTHON ?= python3.12
VM ?=

.PHONY: test test-% check-comments up down logs ps metrics-up

test:
	$(PYTHON) tools/run_tests.py

test-%:
	$(PYTHON) tools/run_tests.py $*

check-comments:
	$(PYTHON) tools/check_no_comments.py

up down logs ps metrics-up:
	$(MAKE) -C infra/compose $@ VM=$(VM)
