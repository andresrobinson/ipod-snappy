#!/usr/bin/env sh
set -eu
cd "$(git rev-parse --show-toplevel)"
mkdir -p local
hook=$(git rev-parse --git-path hooks/pre-commit)
case "$hook" in
  .git/hooks/pre-commit|"$PWD/.git/hooks/pre-commit") ;;
  *) echo "Custom hooks directory. Install the privacy check there manually." >&2; exit 1 ;;
esac
if [ -e "$hook" ] && ! grep -q '^# ipod-snappy privacy hook$' "$hook"; then
    echo "Existing pre-commit hook left intact." >&2
    exit 1
fi
mkdir -p "$(dirname "$hook")"
cat > "$hook" <<'HOOK'
#!/usr/bin/env sh
# ipod-snappy privacy hook
exec python3 scripts/privacy_check.py
HOOK
chmod +x "$hook"
