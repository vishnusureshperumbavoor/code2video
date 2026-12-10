PY := .venv/bin

.PHONY: setup test doctor preview full clean

setup: $(PY)/c2v

$(PY)/c2v: pyproject.toml
	python3 -m venv .venv
	$(PY)/pip install -e ".[dev]"

test: setup
	$(PY)/pytest -q

doctor: setup
	$(PY)/c2v doctor

preview: setup
	$(PY)/c2v render scenes/seashore.yaml --preview -o seashore_preview.mp4

full: setup
	$(PY)/c2v render scenes/seashore.yaml

clean:
	rm -rf .c2v .c2v-inspect .pytest_cache
	find . -name __pycache__ -type d -exec rm -rf {} +
