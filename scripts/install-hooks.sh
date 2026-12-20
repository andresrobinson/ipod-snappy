#!/usr/bin/env sh
set -eu
cd "$(git rev-parse --show-toplevel)"
mkdir -p local
hooks=$(git rev-parse --git-path hooks)
case "$hooks" in
  .git/hooks|"$PWD/.git/hooks") ;;
  *) echo "Custom hooks directory. Install the privacy and docs checks there manually." >&2; exit 1 ;;
esac
for name in pre-commit commit-msg; do
    hook="$hooks/$name"
    if [ -L "$hook" ] || { [ -e "$hook" ] &&
        ! grep -qx '# ipod-snappy docs hook' "$hook" &&
        ! { [ "$name" = pre-commit ] && grep -qx '# ipod-snappy privacy hook' "$hook"; }; }; then
        echo "Existing $name hook left intact." >&2
        exit 1
    fi
done
mkdir -p "$hooks"
cat > "$hooks/pre-commit" <<'HOOK'
#!/usr/bin/env sh
# ipod-snappy docs hook
set -e
python3 scripts/privacy_check.py
python3 scripts/docs_check.py --pre-commit
HOOK
cat > "$hooks/commit-msg" <<'HOOK'
#!/usr/bin/env sh
# ipod-snappy docs hook
exec python3 scripts/docs_check.py --commit-msg "$1"
HOOK
chmod +x "$hooks/pre-commit" "$hooks/commit-msg"
