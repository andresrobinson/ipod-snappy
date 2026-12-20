# Contributing

Make changes here. **Every change updates the relevant page under docs/ and CHANGELOG.md.** Group notes by model and release version. Keep development status in the model page. Explain each stock site, replacement, default, failure mode and recovery path.

Run commands from the repository root. Use the [README setup](README.md#quick-start). Keep a private list of identifying strings in the ignored file `.privacy-terms`, one per line. Matching ignores case. Empty lines and lines starting with `#` are skipped. Never stage the list.

```sh
scripts/install-hooks.sh
make test
scripts/build-all.sh
git add -p
git diff --cached --check
python3 scripts/privacy_check.py
```

The hook checks both index blobs and tracked working files. For an additional list use `python3 scripts/privacy_check.py --terms "$PRIVATE_TERMS"`. Review every filename, image and diff yourself. Patterns cannot recognize all names or private pixels. Never submit firmware, extracted assets, database copies, history, serials, traces or machine-specific paths. Keep build products in `build/` and device state in `local/`.

The [host tests](docs/testing.md) need no device or firmware. Rebuild the affected model from the pinned inputs before changing a digest. For a deliberate image change, review the complete changed ranges and linked symbols, repeat a clean build and document the new evidence. A digest match alone cannot establish hardware safety. Keep experimental profiles separate from releases.
