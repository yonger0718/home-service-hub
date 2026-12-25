#!/bin/sh
# Enable the push check for this clone: one run covers the main checkout and every worktree, present and future,
# because git reads hooks from the clone's shared hooks folder. Run it once after cloning on a new machine.
#
#   sh tools/push-check/install.sh           install or update
#   sh tools/push-check/install.sh --status  say whether it is installed and current
set -eu

here=$(cd "$(dirname "$0")" && pwd)
source_hook="$here/pre-push"
marker="home-hub push check"

configured=$(git config --get core.hooksPath || true)
if [ -n "$configured" ]; then
  echo "core.hooksPath is set to '$configured': git ignores the shared hooks folder." >&2
  echo "Unset it (git config --unset core.hooksPath) or call tools/push-check/pre-push from the pre-push hook there." >&2
  exit 1
fi

common=$(cd "$(git rev-parse --git-common-dir)" && pwd)
target="$common/hooks/pre-push"

if [ "${1:-}" = "--status" ]; then
  if [ ! -f "$target" ]; then echo "not installed"; exit 1; fi
  if cmp -s "$source_hook" "$target"; then echo "installed and current: $target"; exit 0; fi
  echo "installed but different from tools/push-check/pre-push: $target"; exit 1
fi

if [ -f "$target" ] && ! grep -q "$marker" "$target"; then
  echo "$target exists and is not this hook. Move it away or call tools/push-check/pre-push from it." >&2
  exit 1
fi

mkdir -p "$common/hooks"
cat "$source_hook" > "$target"
chmod 755 "$target"
echo "push check installed: $target (covers every worktree of this clone)"
