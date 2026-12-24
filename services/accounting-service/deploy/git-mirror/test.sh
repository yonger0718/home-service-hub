#!/usr/bin/env bash
# Tests for mirror.sh. Everything happens in a new directory under MIRROR_TEST_ROOT (default /var/tmp), with a local
# repository as the source; nothing outside that directory is read or written, and it is removed at the end.
#
#   ./test.sh                                       the owner's side only (the grant goes to user "nobody")
#   MIRROR_TEST_READERS="a b" MIRROR_TEST_OUTSIDER=c ./test.sh
#       also, through `sudo -n -u`: each reader can fetch from the mirror, the outsider cannot read it.
#       The readers' own git settings are not touched: they run with HOME inside the test directory.
set -uo pipefail
umask 077

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
M="$here/mirror.sh"
read -r -a READERS <<< "${MIRROR_TEST_READERS:-nobody}"
OUTSIDER="${MIRROR_TEST_OUTSIDER:-}"
T=$(mktemp -d "${MIRROR_TEST_ROOT:-/var/tmp}/mirror-test.XXXXXX")
chmod 711 "$T"          # other users may pass through, not list
trap 'rm -rf "$T"' EXIT

pass=0; fail=0
ok()  { pass=$((pass + 1)); echo "ok   $1"; }
bad() { fail=$((fail + 1)); echo "FAIL $1"; }
expect() {  # expect <want rc> <name> <command...>
  local want=$1 name=$2; shift 2
  "$@" > "$T/out" 2>&1; local rc=$?
  if [ "$rc" -eq "$want" ]; then ok "$name"; else bad "$name (rc $rc, wanted $want): $(tail -1 "$T/out")"; fi
}
refused() {  # refused <name> <command...>: any failure counts
  local name=$1; shift
  if "$@" > "$T/out" 2>&1; then bad "$name: it succeeded"; else ok "$name"; fi
}
same() { if [ "$2" = "$3" ]; then ok "$1"; else bad "$1: '$2' is not '$3'"; fi; }

src="$T/source"; D="$T/mirror.git"
sg() { git -C "$src" -c user.name=test -c user.email=test@example.invalid "$@"; }
git init --quiet --initial-branch=main "$src"
echo one > "$src/file"; sg add file; sg commit --quiet -m one
sg branch other; sg tag v1
first=$(sg rev-parse main)
main_at() { git --git-dir="$D" rev-parse --verify --quiet refs/heads/main || echo "(empty)"; }

# --- setup
expect 1 "setup refuses a user that does not exist" "$M" setup "$D" "$src" no-such-user-here
expect 1 "setup refuses the owner as a reader" "$M" setup "$D" "$src" "$(id -un)"
[ ! -e "$D" ] && ok "a refused setup creates nothing" || bad "a refused setup left $D"
expect 0 "setup creates the mirror" "$M" setup "$D" "$src" "${READERS[@]}"
expect 1 "setup refuses an existing path" "$M" setup "$D" "$src" "${READERS[@]}"
same "the mirror is empty after setup" "$(main_at)" "(empty)"
expect 0 "check passes on a new mirror" "$M" check "$D"

# --- update
expect 1 "update refuses an expected commit the source is not at" "$M" update "$D" 1111111111111111111111111111111111111111
same "a refused first update leaves the mirror empty" "$(main_at)" "(empty)"
expect 0 "first update" "$M" update "$D" "$first"
same "the branch is at the source's commit" "$(main_at)" "$first"
same "only the one branch is mirrored" "$(git --git-dir="$D" for-each-ref --format='%(refname)')" "refs/heads/main"

echo two > "$src/file"; sg commit --quiet -am two; second=$(sg rev-parse main)
expect 1 "update refuses a wrong expected commit" "$M" update "$D" "$first"
same "a refused update moves nothing" "$(main_at)" "$first"
expect 0 "update follows the source forward" "$M" update "$D"
same "the branch moved forward" "$(main_at)" "$second"
expect 0 "update with nothing new" "$M" update "$D" "$second"

sg reset --quiet --hard "$first"
expect 1 "update refuses a source that went back" "$M" update "$D"
same "a rewound source moves nothing" "$(main_at)" "$second"
echo other > "$src/file"; sg commit --quiet -am rewritten
expect 1 "update refuses a rewritten branch" "$M" update "$D"
same "a rewritten source moves nothing" "$(main_at)" "$second"
same "no leftover incoming ref" "$(git --git-dir="$D" for-each-ref --format='%(refname)')" "refs/heads/main"

git --git-dir="$D" config remote.origin.url "$T/not-there"
expect 1 "update fails when the source cannot be reached" "$M" update "$D"
same "a failed fetch moves nothing" "$(main_at)" "$second"
git --git-dir="$D" config remote.origin.url "$src"
sg reset --quiet --hard "$second"; echo three > "$src/file"; sg commit --quiet -am three; third=$(sg rev-parse main)

( flock 9; MIRROR_BRANCH=main "$M" update "$D" > "$T/locked" 2>&1; echo $? > "$T/locked.rc" ) 9> "$D/update.lock"
same "update refuses while another update holds the lock" "$(cat "$T/locked.rc")" "1"
same "a locked-out update moves nothing" "$(main_at)" "$second"
expect 0 "update after the lock is free" "$M" update "$D" "$third"

# --- grants
git --git-dir="$D" gc --quiet
expect 0 "check passes after the owner packs" "$M" check "$D"
same "nothing in the mirror is open to others" \
  "$(find "$D" \( -perm -o+r -o -perm -o+w -o -perm -o+x \) | wc -l)" "0"
victim=$(find "$D/objects" -type f | head -1)
chmod o+r "$victim"
expect 1 "check fails when a file is readable by others" "$M" check "$D"
chmod o-r "$victim"
setfacl -m "u:root:r--" "$victim"
expect 1 "check fails when another user is granted" "$M" check "$D"
setfacl -x "u:root" "$victim"
setfacl -m "g::r--" "$victim"
expect 1 "check fails when the owning group is granted" "$M" check "$D"
echo four > "$src/file"; sg commit --quiet -am four; fourth=$(sg rev-parse main)
expect 1 "update refuses while a file's grants are not as set up" "$M" update "$D"
same "an update refused for grants moves nothing" "$(main_at)" "$third"
setfacl -m "g::---" "$victim"
expect 0 "check passes again" "$M" check "$D"
expect 0 "update after the grants are repaired" "$M" update "$D" "$fourth"
third=$fourth
if [ "$(id -u)" -ne 0 ]; then
  expect 1 "check refuses a mirror of another owner" "$M" check /
fi

# --- other users, when asked for
if [ -n "${MIRROR_TEST_READERS:-}" ]; then
  mkdir "$T/readers"; chmod 1777 "$T/readers"
  install -m 755 "$M" "$T/mirror.sh"     # the readers cannot be assumed to reach this checkout
  for r in "${READERS[@]}"; do
    as() { ( cd "$T" && sudo -n -u "$r" env HOME="$T/readers/$r" GIT_CONFIG_NOSYSTEM=1 "$@" ); }
    sudo -n -u "$r" mkdir -m 700 "$T/readers/$r"
    as git init --quiet "$T/readers/$r/checkout"
    expect 0 "$r attaches a checkout and fetches" as bash "$T/mirror.sh" attach "$D" "$T/readers/$r/checkout"
    same "$r sees the mirror's commit" "$(as git -C "$T/readers/$r/checkout" rev-parse refs/remotes/mirror/main 2>/dev/null)" "$third"
    same "$r reads the branch" "$(as git ls-remote "$D" refs/heads/main 2>/dev/null | cut -c1-40)" "$third"
    expect 0 "$r attaches again, called from a directory it cannot read" \
      sudo -n -u "$r" env HOME="$T/readers/$r" GIT_CONFIG_NOSYSTEM=1 bash "$T/mirror.sh" attach "$D" "$T/readers/$r/checkout"
    same "$r names the mirror as safe once" "$(as git config --global --get-all safe.directory | grep -Fxc "$D")" "1"
    refused "$r cannot write into the mirror" as touch "$D/objects/written-by-reader"
    refused "$r cannot move the branch" as git --git-dir="$D" update-ref refs/heads/main "$first"
    refused "$r cannot run an update" as bash "$T/mirror.sh" update "$D"
    sudo -n -u "$r" rm -rf "$T/readers/$r"
  done
  same "the branch is where the owner left it" "$(main_at)" "$third"
  expect 0 "check passes after the readers fetched" "$M" check "$D"
fi
if [ -n "$OUTSIDER" ]; then
  refused "$OUTSIDER cannot read a file of the mirror" sudo -n -u "$OUTSIDER" cat "$D/HEAD"
  refused "$OUTSIDER cannot list the mirror" sudo -n -u "$OUTSIDER" ls "$D"
  refused "$OUTSIDER cannot read an object file" sudo -n -u "$OUTSIDER" cat "$(find "$D/objects" -type f -name '*.pack' | head -1)"
  mkdir -m 1777 "$T/outsider"; sudo -n -u "$OUTSIDER" mkdir -m 700 "$T/outsider/home"
  out() { ( cd "$T" && sudo -n -u "$OUTSIDER" env HOME="$T/outsider/home" GIT_CONFIG_NOSYSTEM=1 "$@" ); }
  out git config --global --add safe.directory "$D"       # even when the outsider calls the mirror safe
  refused "$OUTSIDER cannot fetch from the mirror" out git ls-remote "$D"
  sudo -n -u "$OUTSIDER" rm -rf "$T/outsider/home"
fi

echo "passed $pass, failed $fail"
[ "$fail" -eq 0 ]
