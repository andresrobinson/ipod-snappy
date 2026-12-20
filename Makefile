.PHONY: test
test:
	mkdir -p build local
	TMPDIR="$(CURDIR)/build" PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=".:sync:tools/mini:$$PYTHONPATH" python3 -m pytest -p no:cacheprovider -q tests
