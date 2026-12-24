#!/usr/bin/env bash
# A read-only bare mirror of one branch, for service users that must not hold a credential for the code host.
# The operator owns and updates the mirror; the readers named at setup are the only other users that can read it.
#
#   mirror.sh setup  DIR SOURCE_URL READER [READER...]   create the mirror (empty) and grant the readers
#   mirror.sh update DIR [EXPECTED_SHA]                  fetch the branch; move it only after the checks pass
#   mirror.sh check  DIR                                 check owner, modes and grants of every file
#   mirror.sh attach DIR CHECKOUT                        (as a reader) point remote "mirror" of CHECKOUT at DIR, fetch
#
# Exit codes: 0 done, 1 refused or failed (the message says where the branch is), 2 usage.
# The branch is MIRROR_BRANCH (default main). Nothing here deploys anything; see README.md.
set -euo pipefail
umask 077

BRANCH="${MIRROR_BRANCH:-main}"
INCOMING="refs/incoming/${BRANCH}"
ZERO=0000000000000000000000000000000000000000   # "the ref must not exist yet" for update-ref

die() { echo "mirror: $*" >&2; exit 1; }
usage() { sed -n '2,11p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2; exit 2; }

g() { git --git-dir="$DIR" "$@"; }

need_mirror() {
  [ -d "$DIR" ] || die "$DIR does not exist; run setup first"
  [ "$(g rev-parse --is-bare-repository 2>/dev/null)" = "true" ] || die "$DIR is not a bare repository"
  [ -O "$DIR" ] || die "$DIR is not owned by $(id -un); only its owner updates or checks it"
}

readers() { g config --get-all mirror.reader || true; }

# Named-user entries of an access or default list, one "user:perms" per line, sorted.
acl_users() { getfacl --absolute-names --omit-header "$@" 2>/dev/null | sed -n 's/^user:\([^:][^:]*\):\(...\).*$/\1:\2/p' | sort; }

setup() {
  [ $# -ge 3 ] || usage
  DIR=$1; local url=$2; shift 2
  command -v setfacl >/dev/null && command -v getfacl >/dev/null || die "setfacl and getfacl are required"
  [ ! -e "$DIR" ] || die "$DIR exists; setup never touches an existing path"
  local parent; parent=$(dirname "$DIR")
  [ -d "$parent" ] && [ -w "$parent" ] || die "$parent must exist and be writable by $(id -un)"
  local reader
  for reader in "$@"; do
    id -u "$reader" >/dev/null 2>&1 || die "no such user: $reader"
    [ "$reader" != "$(id -un)" ] || die "$reader is the owner; name only the other users that read the mirror"
  done

  git init --quiet --bare "$DIR"
  chmod 700 "$DIR"
  # Default entries first, so everything created from here on inherits them; then the files that exist already.
  for reader in "$@"; do
    find "$DIR" -type d -exec setfacl -m "d:u:${reader}:r-x" {} +
    setfacl -R -m "u:${reader}:rX" "$DIR"
    g config --add mirror.reader "$reader"
  done
  g config remote.origin.url "$url"
  g config remote.origin.fetch "+refs/heads/${BRANCH}:${INCOMING}"   # one branch, into a ref no reader uses
  g config remote.origin.tagOpt --no-tags
  g config gc.auto 0                                                 # the owner packs; a reader never writes
  g symbolic-ref HEAD "refs/heads/${BRANCH}"
  check_files || die "the new mirror's grants are not as intended; remove $DIR and look at the messages above"
  echo "mirror: created $DIR for branch ${BRANCH}; readers: $*; it is empty until the first update"
}

# Every path: owned by the caller, nothing for group or others, exactly the readers as named users.
check_files() {
  local want bad=0 path mode kind got
  want=$(readers | sed 's/$/:r-x/' | sort)
  [ -n "$want" ] || die "no readers are recorded in $DIR"
  while IFS= read -r -d '' path; do
    [ -O "$path" ] || { echo "mirror: not owned by $(id -un): $path" >&2; bad=1; continue; }
    mode=$(stat -c '%a' "$path"); kind=$(stat -c '%F' "$path")
    # With an access list the group bits show the mask, so only the bits for others can be read from the mode.
    [ "$((8#$mode & 7))" -eq 0 ] || { echo "mirror: readable by others ($mode): $path" >&2; bad=1; }
    got=$(acl_users "$path")
    if [ "$kind" = "directory" ]; then
      [ "$got" = "$want" ] || { echo "mirror: grants differ on $path" >&2; bad=1; }
      [ "$(getfacl --absolute-names --omit-header --default "$path" 2>/dev/null \
            | sed -n 's/^user:\([^:][^:]*\):\(...\).*$/\1:\2/p' | sort)" = "$want" ] \
        || { echo "mirror: default grants differ on $path" >&2; bad=1; }
    else
      # A file carries r-- or r-x for each reader, never w, and no other named user.
      [ "$(printf '%s\n' "$got" | cut -d: -f1)" = "$(printf '%s\n' "$want" | cut -d: -f1)" ] \
        || { echo "mirror: grants differ on $path" >&2; bad=1; }
      ! printf '%s\n' "$got" | grep -q ':.w' || { echo "mirror: a reader may write $path" >&2; bad=1; }
    fi
    [ -z "$(getfacl --absolute-names --omit-header "$path" 2>/dev/null | sed -n 's/^group:[^:][^:]*:.*$/x/p')" ] \
      || { echo "mirror: a named group is granted on $path" >&2; bad=1; }
    [ "$(getfacl --absolute-names --omit-header "$path" 2>/dev/null | sed -n 's/^group::\(...\).*$/\1/p')" = "---" ] \
      || { echo "mirror: the owning group is granted on $path" >&2; bad=1; }
  done < <(find "$DIR" -print0)
  [ "$bad" -eq 0 ]
}

check() {
  [ $# -eq 1 ] || usage
  DIR=$1; need_mirror
  check_files || die "the grants of $DIR are not as set up"
  local at; at=$(g rev-parse --verify --quiet "refs/heads/${BRANCH}" || echo "(empty)")
  echo "mirror: $DIR ok; ${BRANCH} at ${at}; readers: $(readers | tr '\n' ' ')"
}

update() {
  [ $# -ge 1 ] && [ $# -le 2 ] || usage
  DIR=$1; local expected=${2:-}; need_mirror
  exec 9>"$DIR/update.lock"
  flock -n 9 || die "another update of $DIR is running"

  local old new
  old=$(g rev-parse --verify --quiet "refs/heads/${BRANCH}" || true)
  g update-ref -d "$INCOMING" 2>/dev/null || true
  # A failed or partial fetch moves nothing a reader sees: the branch only moves at the end, below.
  g fetch --quiet --no-tags origin || die "fetch failed; ${BRANCH} stays at ${old:-(empty)}"
  new=$(g rev-parse --verify --quiet "$INCOMING") || die "the source has no branch ${BRANCH}; ${BRANCH} stays at ${old:-(empty)}"

  refuse() { g update-ref -d "$INCOMING" 2>/dev/null || true; die "$1; ${BRANCH} stays at ${old:-(empty)}"; }
  [ -z "$expected" ] || [ "$new" = "$expected" ] || refuse "the source is at $new, not the expected $expected"
  g rev-list --objects --quiet "$new" 2>/dev/null || refuse "the fetched history of $new is incomplete"
  if [ -n "$old" ] && [ "$old" != "$new" ]; then
    g merge-base --is-ancestor "$old" "$new" || refuse "the source rewound or rewrote ${BRANCH} ($old is not in $new)"
  fi

  # The fetched objects are on disk now; the readers must not be shown a branch whose files are not as set up.
  check_files || refuse "the grants of $DIR are not as set up"

  if [ "$old" != "$new" ]; then
    # Compare-and-swap: fails if the branch moved since it was read.
    g update-ref "refs/heads/${BRANCH}" "$new" "${old:-$ZERO}" || refuse "could not move ${BRANCH}"
  fi
  g update-ref -d "$INCOMING"
  check_files || die "${BRANCH} is now at ${new}, but the grants of $DIR are not as set up"
  echo "mirror: ${BRANCH} ${old:-(empty)} -> ${new}"
}

attach() {
  [ $# -eq 2 ] || usage
  DIR=$1; local checkout=$2
  case "$DIR" in /*) ;; *) die "name the mirror by its full path" ;; esac
  # The caller may stand in a directory this user cannot read (sudo from the operator's home); git needs one it can.
  cd "$checkout" 2>/dev/null || die "$(id -un) cannot enter $checkout"
  checkout=$PWD
  git -C "$checkout" rev-parse --git-dir >/dev/null 2>&1 || die "$checkout is not a git checkout"
  [ -r "$DIR/HEAD" ] || die "$(id -un) cannot read $DIR; it is not one of the mirror's readers"
  if git -C "$checkout" remote get-url mirror >/dev/null 2>&1; then
    git -C "$checkout" remote set-url mirror "$DIR"
  else
    git -C "$checkout" remote add mirror "$DIR"
  fi
  git -C "$checkout" config remote.mirror.fetch "+refs/heads/${BRANCH}:refs/remotes/mirror/${BRANCH}"
  git -C "$checkout" config remote.mirror.tagOpt --no-tags
  local err
  if ! err=$(git -C "$checkout" fetch --quiet mirror 2>&1); then
    # The mirror belongs to another user. A git that refuses such a repository says so; only then is it named as
    # safe for this user, and the fetch tried once more.
    case "$err" in
      *"dubious ownership"*)
        git config --global --add safe.directory "$DIR"
        git -C "$checkout" fetch --quiet mirror || die "fetch from $DIR failed; the checkout is unchanged" ;;
      *) echo "$err" >&2; die "fetch from $DIR failed; the checkout is unchanged" ;;
    esac
  fi
  echo "mirror: $checkout sees mirror/${BRANCH} at $(git -C "$checkout" rev-parse "refs/remotes/mirror/${BRANCH}")"
}

[ $# -ge 1 ] || usage
cmd=$1; shift
case "$cmd" in
  setup|update|check|attach) "$cmd" "$@" ;;
  *) usage ;;
esac
