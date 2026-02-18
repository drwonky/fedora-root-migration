.DEFAULT_GOAL := install

VENV_DIR ?= .venv
PYTHON ?= python3

ifeq ($(shell command -v uv >/dev/null 2>&1; echo $$?),0)
INSTALL_CMD = uv pip install --python $(VENV_DIR)/bin/python -r requirements-dev.txt
else
INSTALL_CMD = $(VENV_DIR)/bin/pip install -r requirements-dev.txt
endif

.PHONY: help venv install test clean

help:
	@echo "Targets:"
	@echo "  make venv    - create virtual environment ($(VENV_DIR))"
	@echo "  make install - create venv and install dependencies (default target)"
	@echo "  make test    - run test suite inside venv"
	@echo "  make clean   - remove venv and caches"

venv:
	$(PYTHON) -m venv $(VENV_DIR)
	$(VENV_DIR)/bin/python -m pip install --upgrade pip

install: venv
	$(INSTALL_CMD)

test: install
	$(VENV_DIR)/bin/pytest -q

clean:
	rm -rf $(VENV_DIR) .pytest_cache __pycache__ tests/__pycache__
