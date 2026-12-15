PYTHON ?= python3

.PHONY: install test cov lint clean

install:
	$(PYTHON) -m pip install -e ".[dev]"

test:
	$(PYTHON) -m pytest

cov:
	$(PYTHON) -m pytest --cov --cov-report=term --cov-report=html

lint:
	$(PYTHON) -m compileall -q pipewright

clean:
	rm -rf build dist *.egg-info .pytest_cache .coverage htmlcov
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
