# Contributing

Make changes here. **Every change updates the relevant page under docs/ and CHANGELOG.md.** Group notes by model and release version. Keep development status in the model page. Explain each stock site, replacement, default, failure mode and recovery path.

## Docs freshness

Run `scripts/install-hooks.sh` after cloning or updating the hooks. Stage documentation with the change. The minimum checks apply to each commit, including removals and both sides of a rename.

| Changed paths | Update in the same commit |
|---|---|
| `firmware/<model>/`, `tools/<model>/`, `tests/<model>/` | `docs/<model>.md` for each model and `CHANGELOG.md` |
| `sync/` or `tests/sync/` | `docs/sync.md` and `CHANGELOG.md` |
| Shared files under `tools/` | `docs/tools.md` |
| `scripts/` | This guide or the relevant Markdown page under `docs/` |
| `firmware/releases.sha256` | Update the [output table](README.md#build-output-hashes) or the affected model page with the output path, version and full SHA-256 on one table row. Remove obsolete rows. |

Run `python3 scripts/docs_check.py` to check the index. Pre-commit blocks privacy findings and previews missing docs. Git supplies the message later, so commit-msg repeats the docs check and blocks omissions. CI runs the generic privacy rules without a private list and checks each commit independently. For merges it checks changes that differ from every parent. Reproduce a range with `python3 scripts/docs_check.py --range origin/main..HEAD`. A later documentation commit cannot fix an earlier omission in that range.

Only in the rare case of a pure refactor with unchanged behavior, put one trailer in the final paragraph after a blank line. Explain why the docs still apply.

```text
Docs-Not-Needed: Renamed a local variable without changing the calculation.
```

A blank reason fails. Reviewers should check the justification. This exception never waives privacy or release hash checks.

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
