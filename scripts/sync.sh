#!/usr/bin/env bash
# Push the difference between the local matura.lol repo and arkusze corpus
# to the VPS. The server is checked first: the script reads the remote
# file manifests (path + size) and streams only files that are missing on
# the server or have a different size. No tarball ever goes up whole.
#
# Local tree -> remote tree:
#   ~/Documents/search.matugen  ->  ~/apps/matura.lol
#   ~/Documents/arkusze         ->  ~/apps/arkusze
#
# Deletions are never propagated; removed local files stay on the server.
#
# Authentication uses the key at ~/serwer_ssh (override with KEY=...). Its
# passphrase is asked once per run; load the key into ssh-agent to skip that.
# All ssh calls share one multiplexed connection, and the server password is
# used only if the key is rejected. To skip the key entirely and use the
# password:
#   KEY= scripts/sync.sh
set -euo pipefail

# Force byte-wise collation so sort/join/comm agree on ordering. Under a
# UTF-8 locale the three disagree on punctuation, and join/comm then refuse
# to work ("input is not in sorted order") or silently drop entries.
export LC_ALL=C

HOST=162.19.247.146
RUSER=debian
KEY="${KEY-$HOME/serwer_ssh}"   # empty (KEY= ...) = skip the key, use the server password
LOCAL_REPO="${LOCAL_REPO:-$HOME/Documents/search.matugen}"
LOCAL_ARKUSZE="${LOCAL_ARKUSZE:-$HOME/Documents/arkusze}"
REMOTE_BASE="apps"

# Every call shares one multiplexed ssh connection, so the key passphrase (or
# the server password, if the key is rejected) is typed once per run.
sshx() {
    ssh -o StrictHostKeyChecking=accept-new \
        -o PreferredAuthentications=publickey,keyboard-interactive,password \
        -o NumberOfPasswordPrompts=3 \
        -o ControlMaster=auto -o "ControlPath=$CTL" -o ControlPersist=600 \
        ${KEY:+-i "$KEY"} "$RUSER@$HOST" "$@"
}

command -v ssh >/dev/null || { echo "ssh not found" >&2; exit 1; }
[ -z "$KEY" ] || [ -f "$KEY" ] || { echo "ssh key not found: $KEY" >&2; exit 1; }
[ -d "$LOCAL_REPO" ] || { echo "missing local repo: $LOCAL_REPO" >&2; exit 1; }
[ -d "$LOCAL_ARKUSZE" ] || { echo "missing local corpus: $LOCAL_ARKUSZE" >&2; exit 1; }
for opt in "$@"; do
    case "$opt" in
        --init) ;; # accepted for compatibility; the server manifest makes it moot
        *) echo "unknown option: $opt" >&2; exit 1 ;;
    esac
done

TMP="$(mktemp -d)"
CTL="$TMP/sync-ssh"
trap 'ssh -o "ControlPath=$CTL" -O exit "$RUSER@$HOST" >/dev/null 2>&1 || true; rm -rf "$TMP"' EXIT

probe() { sshx "echo ok" >/dev/null 2>&1; }

if ! probe; then
    echo "sync: could not authenticate to $RUSER@$HOST" >&2
    if [ -n "$KEY" ]; then
        echo "      key: $KEY — load it with ssh-add, or unset KEY to use the password" >&2
    else
        echo "      check the server password, or set KEY=<keyfile> to use a key" >&2
    fi
    exit 1
fi

echo "sync: reading server manifests ..."
sshx "mkdir -p $REMOTE_BASE/matura.lol $REMOTE_BASE/arkusze" || true
sshx "cd $REMOTE_BASE/matura.lol && find . -type f -printf '%P %s\n'" > "$TMP/remote_repo.man" || true
sshx "cd $REMOTE_BASE/arkusze && find . -type f -printf '%P %s\n'" > "$TMP/remote_ark.man" || true

repo_diff() { # $1 manifest of tree  => changed paths on stdout
    local tree="$1" man="$2"
    (cd "$tree" && find . -type f \
        ! -path '*/.git/*' ! -path '*/.venv/*' ! -path '*/.uv-cache*/*' \
        ! -path '*/.pytest_cache/*' ! -path '*/.ruff_cache/*' \
        ! -path '*/__pycache__/*' ! -name '*.log' ! -name '*.tar.zst' \
        ! -name '*.part' \
        -printf '%P %s\n') | sort > "$TMP/local.man"
    sort "$man" > "$TMP/remote.sorted.man"
    # join on path (col 1): push when path missing remotely or size differs
    join -j 1 -o 0,1.2,2.2 "$TMP/local.man" "$TMP/remote.sorted.man" 2>/dev/null \
        | awk '$2 != $3 {print $1}' > "$TMP/differed" || true
    comm -23 <(cut -d' ' -f1 "$TMP/local.man") \
             <(cut -d' ' -f1 "$TMP/remote.sorted.man") > "$TMP/missing" || true
    sort -u "$TMP/differed" "$TMP/missing"
}

repo_diff "$LOCAL_REPO" "$TMP/remote_repo.man" | grep -v '^\.sync/' > "$TMP/repo.list" || : > "$TMP/repo.list"
repo_diff "$LOCAL_ARKUSZE" "$TMP/remote_ark.man" | grep -v '^$' > "$TMP/arkusze.list" || : > "$TMP/arkusze.list"

n_repo=$(wc -l < "$TMP/repo.list" | tr -d ' ')
n_ark=$(wc -l < "$TMP/arkusze.list" | tr -d ' ')
[ "$n_repo" = 0 ] && [ "$n_ark" = 0 ] && { echo "sync: server already up to date"; exit 0; }
echo "sync: pushing $n_repo repo file(s) and $n_ark arkusze file(s)"

push_tree() { # $1 source dir, $2 path list (relative), $3 remote dir
    local src="$1" list="$2" dest="$3"
    [ -s "$list" ] || return 0
    tar -C "$src" -T "$list" -czf - --ignore-failed-read | \
        sshx "tar -x -z -C $REMOTE_BASE/$dest" && echo "sync: $dest pushed" || exit 1
}

push_tree "$LOCAL_REPO" "$TMP/repo.list" matura.lol
push_tree "$LOCAL_ARKUSZE" "$TMP/arkusze.list" arkusze
echo "sync: done"
