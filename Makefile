PY ?= python3
UV ?= uv
VENV ?= .venv

.PHONY: help venv install test check clean

help:
	@echo "make venv    - create .venv and install the package (editable)"
	@echo "make test    - run the unit tests"
	@echo "make check   - bash syntax + python compile check"
	@echo "make clean   - remove venv / build / cache artifacts"

venv: $(VENV)/bin/python

$(VENV)/bin/python:
	$(UV) venv $(VENV) --python 3.12
	$(UV) pip install --python $(VENV)/bin/python -e .

install: venv

test: venv
	$(VENV)/bin/python -m unittest discover -s tests -v

check: venv
	$(VENV)/bin/python -m py_compile src/wxdump_muse/*.py
	bash -n muse/run.sh muse/hook/wechat-db-hook.sh scripts/*.sh

clean:
	rm -rf $(VENV) .pytest_cache build dist *.egg-info src/*.egg-info
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
