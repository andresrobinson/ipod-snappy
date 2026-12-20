# Contributing

Make changes here. **Every change updates the relevant page under docs/ and CHANGELOG.md.** Group notes by model and release version. Keep development status in the model page. Explain each stock site, replacement, default, failure mode and recovery path.

## Review and testing

Follow the [development process](docs/setup.md#who-does-what). Trace the stock path first. Include the relevant docs and CHANGELOG entry with the patch. Run the privacy check on the staged change, including new files. Have a different model review the work before any device test. Run the offline checks and verify the build twice. The owner must approve each flash.

For supervised tests, follow the [release checks](docs/testing.md). Read the screen before every key. Leave volume and settings alone. Stop if someone is using the player. Compare Likes, ratings and settings before and after every run. Resolve any unexpected differences before landing the change.

## Local checks

Run commands from the repository root. Use the [README setup](README.md#quick-start). Keep a private list of identifying strings in the ignored file `.privacy-terms`, one per line. Matching ignores case. Empty lines and lines starting with `#` are skipped. Never stage the list.

```sh
scripts/install-hooks.sh
make test
scripts/build-all.sh
scripts/build-all.sh
git add -p
git diff --cached --check
python3 scripts/privacy_check.py
```

The hook checks both index blobs and tracked working files. For an additional list use `python3 scripts/privacy_check.py --terms "$PRIVATE_TERMS"`. Review every filename, image and diff yourself. Patterns cannot recognize all names or private pixels. The size check accepts the bench JPEG only at its reviewed path and digest. Check pixels and metadata again before replacing it. Never submit firmware, extracted assets, database copies, history, serials, traces or machine-specific paths. Keep build products in `build/` and device state in `local/`.

The [host tests](docs/testing.md) need no device or firmware. Rebuild the affected model from the pinned inputs before changing a digest. For a deliberate image change, review the complete changed ranges and linked symbols, repeat a clean build and document the new evidence. A digest match alone cannot establish hardware safety. Keep experimental profiles separate from releases.
