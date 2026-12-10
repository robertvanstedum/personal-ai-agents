#!/bin/zsh
# install_three_builders.sh dev|prod [--check] [--restore] [--no-restart]
#
# Lets Master Craftsman delegate builds to Codex and Grok CLI, as well as Claude Code, on one of the Mac's version 1
# delegation runners (docs/specs/three_builders_2026-12-09.md). It goes on top of the builder sandbox
# (install_builder_tests.sh, PR 878), which must be installed first. It changes six files in the installed bundle and
# nothing else (runner.py stays as it is):
#   commands.py, builder_pytest.py, cost.py, envelope.py, dispatcher_adapter.py   replaced by SOURCE's files
#   grok_fence.py                                                                new: the fence around a Grok build
# Every installed file must have the hash below before anything changes, and every result the hash after; anything else
# stops the script with nothing changed. If any step fails, the old files are put back. They are kept in
# <runner>/backup-three-builders-<time>/. The runner advertises grok, and Codex builds, only after its restart; the
# dispatcher sends them only once the server side of the same release is deployed.
#
#   --check       says what it would do and changes nothing
#   --restore     puts the newest backup back (only if the installed files are exactly this script's result)
#   --no-restart  changes the files only (tests; or restart the runner yourself while it is idle)
#
# It runs only while the runner holds no job (as install_builder_tests.sh). The production runner needs the owner's yes
# and a tracking ticket before this runs (AGENTS.md).
# The files come from SOURCE, the reviewed three-builders commit, not from the working tree: a release branch that also
# carries other runner work (the staging line's version 2 lane) still installs exactly these files on the Mac.
set -euo pipefail
SOURCE=f082ea3e02929c850f5f18fb481b3352115cd05b

RUNNER=c5bdb60fdb89d951f3bc12d6bf5766a8df7c293ae8f0099e40a8c5fe2be6e87d       # the builder-tests runner.py, unchanged
FILES=(commands.py builder_pytest.py cost.py envelope.py dispatcher_adapter.py grok_fence.py)
FROM=(2bc4833e3971f87d31e83c883725c032b01ae3cd94fe42a219e1a277da64ab65          # the sandbox version (PR 878)
      9a740d5575bb6631a7bf610b9302151fed3579828bd83f2675155a7c8e36455a
      1cfff2a440f2aeef6d7ca2d886a6024b2704f82b041df5043665a50252c12eda          # main's, as installed
      ec11d1b57b634bada29b0b182a961e157aea53d1af1e7044f26077863a89b3cc
      4581a230b089e561e63edd1e9cc500f30b71d19974b8348f930ea660008b1d0d
      absent)
TO=(d3188d5c5a3172e107895e9d070b0e821e6ac9741650491157d30f8ffb2d1509
    95e5d345c7733536b73bbfbcf6309606959fb87f36571d54d2c6514ae960d880
    46fad7716c6ae33b8263649ea48f76b8f694fb70889d1eedb9e3698d92da588e
    ff494aa0258ad43ca33d5c8ce453d4490c8262fa8a45f8fca0aa2e51c41a6fa1
    69769ec6027527dc121148320813ab4d1d70dc7af03c1a167e3f49ba9300e833
    286dd81fa886bfba4a2eeec8615045f6bb98ace5dbc56833d455ed5832a60aac)

which=${1:-}; shift || true
mode=install
for a in "$@"; do case $a in --restore) mode=restore;; --check) check=1;; --no-restart) norestart=1;; *) echo "unknown option $a"; exit 2;; esac; done
case $which in dev|prod) ;; *) echo "usage: install_three_builders.sh dev|prod [--check] [--restore] [--no-restart]"; exit 2;; esac

repo=${0:A:h:h:h}
root=$HOME/minimoi-runtime/runner-$which
pkg=$root/bundle/core/mc_delegation_runner
label=ai.minimoi.delegation-runner.$which
sha() { if [[ -f $1 ]]; then shasum -a 256 "$1" | cut -c1-64; else echo absent; fi }
say() { echo "[$which] $*" }
busy() {
  [[ -n "$(ls -A $root/work 2>/dev/null)" ]] && return 0
  local f
  for f in $root/artifacts/*.stage.json(N.mm-15); do grep -q '"stage": *"artifacts"' $f || return 0; done
  return 1
}
state() { local f out=(); for f in $FILES; do out+=($(sha $1/$f)); done; echo ${out[*]} }

[[ -d $pkg ]] || { say "no installed runner at $pkg"; exit 1 }
busy && { say "the runner holds a job now: try again later; nothing changed"; exit 1 }
[[ $(sha $pkg/runner.py) == $RUNNER ]] || { say "runner.py is not the builder-tests version (install_builder_tests.sh first); nothing changed"; exit 1 }
have=($(state $pkg))

put() {      # put <from-folder>: the six files as they are in that folder (absent there: removed here)
  local f
  for f in $FILES; do
    if [[ -f $1/$f ]]; then cp $1/$f $pkg/$f.new; chmod 644 $pkg/$f.new; mv $pkg/$f.new $pkg/$f; else chmod -R u+rwx $pkg/$f 2>/dev/null; rm -rf $pkg/$f; fi
  done
}

if [[ $mode == restore ]]; then
  [[ ${have[*]} == ${TO[*]} ]] || { say "installed files are not this script's result; nothing changed"; exit 1 }
  backups=($root/backup-three-builders-*(N/))
  backup=${backups[-1]:-}
  [[ -n $backup && "$(state $backup)" == "${FROM[*]}" ]] || { say "no sound backup found; nothing changed"; exit 1 }
  [[ -n ${check:-} ]] && { say "would put back $backup"; exit 0 }
  put $backup
  say "put back $backup"
else
  [[ ${have[*]} == ${TO[*]} ]] && { say "already installed; nothing to do"; exit 0 }
  [[ ${have[*]} == ${FROM[*]} ]] \
    || { say "installed files are not the expected version ($(for i in {1..${#FILES}}; do [[ ${have[$i]} == ${FROM[$i]} ]] || echo -n "${FILES[$i]} ${have[$i][1,12]} "; done)); nothing changed"; exit 1 }
  src=$(mktemp -d); trap 'rm -rf $src' EXIT
  for f in $FILES; do
    git -C $repo show ${SOURCE}:core/mc_delegation_runner/$f > $src/$f 2>/dev/null || { say "commit $SOURCE is not in this checkout; nothing changed"; exit 1 }
  done
  [[ "$(state $src)" == "${TO[*]}" ]] || { say "the files of $SOURCE are not the reviewed ones; nothing changed"; exit 1 }
  [[ -n ${check:-} ]] && { say "would install $(for i in {1..${#FILES}}; do echo -n "${FILES[$i]} ${TO[$i][1,12]} "; done)then restart $label"; exit 0 }
  backup=$root/backup-three-builders-$(date +%Y%m%dT%H%M%S); mkdir -m 700 $backup
  for f in $FILES; do [[ -f $pkg/$f ]] && cp -p $pkg/$f $backup/; done
  put_back() {
    trap - ERR; set +e
    put $backup
    chmod -R u+rwx $pkg/*.new(N) 2>/dev/null; rm -rf $pkg/*.new(N)
    say "a step failed: the old files are back, nothing else changed"
  }
  trap 'put_back; exit 1' ERR
  put $src
  [[ "$(state $pkg)" == "${TO[*]}" ]] || false
  trap - ERR
  say "installed; old files kept in $backup"
fi

[[ -n ${norestart:-} ]] && { say "files changed, not restarted"; exit 0 }
busy && { say "a job started meanwhile: files are changed, restart $label once it is idle"; exit 1 }
launchctl kickstart -k gui/$(id -u)/$label
sleep 5
say "restarted: $(launchctl list | grep $label)"
