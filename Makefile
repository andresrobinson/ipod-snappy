.PHONY: test
test:
	@python3 -c 'import importlib.util, sys; sys.exit(importlib.util.find_spec("pytest") is None)' || { \
		echo "pytest is missing. Activate your Python environment and run python3 -m pip install -r requirements.txt" >&2; \
		exit 1; \
	}
	mkdir -p build local
	TMPDIR="$(CURDIR)/build" PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=".:sync:tools/mini:$$PYTHONPATH" python3 -m pytest -p no:cacheprovider -q tests
