# Read-only code mirror for the service users

Not installed by anything in this repository. Nothing here deploys or restarts a service.

The accounting API, worker and verify users each keep a checkout that a deploy moves to an approved commit. They
fetch that commit themselves and hold no credential for the code host, which only works while the repository can
be read without one. `mirror.sh` keeps a bare copy of the `main` branch on the host instead: the operator updates it
with the operator's own access, and the service users fetch from it.

## What the mirror is

- A bare repository outside every home directory, owned by the operator, mode 700.
- Read access is one access-list entry per reader (`setfacl`), on every file and as the default of every directory,
  so files written by a later update carry it too. No group, no entry for others. The readers are named once, at
  setup, and recorded in the mirror's config (`mirror.reader`).
- It holds one branch (`MIRROR_BRANCH`, default `main`) and no tags, pull request refs or other branches.
- Only its owner can write it. A reader cannot move the branch, add objects or run an update.

## Commands

    mirror.sh setup  DIR SOURCE_URL READER [READER...]
    mirror.sh update DIR [EXPECTED_SHA]
    mirror.sh check  DIR
    mirror.sh attach DIR CHECKOUT          # run as a reader

`setup` refuses an existing path, an unknown user and the owner as a reader, and leaves the mirror empty.

`update` fetches the branch into a ref no reader uses, and moves the branch only after every check passes:

| What happens | Result |
| --- | --- |
| The source cannot be reached, or the fetch fails part-way | exit 1, branch unchanged |
| `EXPECTED_SHA` is given and the source is at another commit | exit 1, branch unchanged |
| The fetched history is incomplete | exit 1, branch unchanged |
| The source went back or was rewritten (the mirror's commit is not in the new one) | exit 1, branch unchanged |
| Another update is running | exit 1, branch unchanged |
| A file's owner, mode or grants are not as set up, the fetched files included | exit 1, branch unchanged; the message names the path |

A reader therefore sees the last commit that passed, or the new one, never a partial state. There is no timer: the
mirror is updated by the deploy step that needs it, so it is never silently stale. The cost of a failed update is
that this deploy stops before any checkout is touched; the services keep running the commit they run.

`check` goes over every path: owned by the caller, nothing for the owning group or for others, exactly the recorded
readers as named users (and as the default on directories), no reader with write. Run it after anything that copies
or restores the directory; a copy made without access lists fails here.

`attach` points the remote `mirror` of a reader's checkout at the mirror and fetches. The checkout's other remotes
and its checked-out commit are untouched. Git refuses to read a repository of another user unless the reading user
names it as safe; when git says so, `attach` adds one `safe.directory` line for the mirror to that user's global git
config, and nothing else.

## Use in a deploy

One-time, by the operator (the parent directory needs root once; the names are examples):

    sudo install -d -o "$USER" -g "$USER" -m 0711 /srv/homehub-git
    mirror.sh setup /srv/homehub-git/home-service-hub.git <source url> <api user> <worker user> <verify user>
    mirror.sh update /srv/homehub-git/home-service-hub.git
    install -m 0755 mirror.sh /srv/homehub-git/mirror.sh      # a copy the readers can reach
    for u in <api user> <worker user> <verify user>; do
      sudo -u "$u" -H /srv/homehub-git/mirror.sh attach /srv/homehub-git/home-service-hub.git <that user's checkout>
    done

Every deploy, before any checkout moves:

    mirror.sh update /srv/homehub-git/home-service-hub.git "$SHA_OF_MAIN"    # stop the deploy if this fails
    sudo -u <user> -H git -C <checkout> fetch --quiet mirror
    sudo -u <user> -H git -C <checkout> merge-base --is-ancestor "$SHA" refs/remotes/mirror/main

The deploy checks the commit it was told to deploy against `mirror/main`, so a mirror that is behind can only make
a deploy refuse; it cannot make it deploy something else.

The mirror is not a backup. It can be rebuilt from the source at any time: move the old directory away, run `setup`
and `update` again; the readers' remotes keep pointing at the same path.

## Tests

    ./test.sh
    MIRROR_TEST_READERS="<user> <user>" MIRROR_TEST_OUTSIDER=<user> ./test.sh

The first form needs no other account. The second also checks, through `sudo -n -u`, that each reader can attach and
fetch and cannot write, and that the outsider cannot read, list or fetch. Both work in a new directory under
`/var/tmp` (or `MIRROR_TEST_ROOT`) with a local repository as the source and remove it at the end; the readers run
with a `HOME` inside that directory, so their own git settings are not changed.
