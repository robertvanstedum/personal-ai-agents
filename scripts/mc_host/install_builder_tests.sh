#!/bin/zsh
# install_builder_tests.sh dev|prod [--check] [--restore] [--no-restart]
#
# Lets a delegated Claude Code build run the repository's tests on one of the Mac's version 1 delegation runners
# (docs/specs/builder_runs_tests_2026-12-09.md). It changes exactly three files in the installed bundle:
#   core/mc_delegation_runner/builder_pytest.py   new, this commit's file
#   core/mc_delegation_runner/commands.py         replaced by this commit's file
#   core/mc_delegation_runner/runner.py           patched with patches/builder_runs_tests_runner.patch (four lines)
# The installed runner.py is not main's (it still opens draft pull requests), so it is patched, not replaced. The
# installed files must be one of the known versions below before anything changes (as first installed, or an earlier
# builder-tests version, which gets the two new files only), and the results the hashes after; anything
# else stops the script with nothing changed. The new files go in first (the new commands.py works with the old
# runner.py), runner.py last; if any step fails, the old files are put back. They are kept in
# <runner>/backup-builder-tests-<time>/.
#
#   --check       says what it would do and changes nothing
#   --restore     puts the newest backup back (only if the installed files are exactly this script's result)
#   --no-restart  changes the files only (tests; or restart the runner yourself while it is idle)
#
# It runs only while the runner holds no job: its work folder is empty and no unfinished job stage was written in the
# last 15 minutes (a claimed job writes its stage before its workspace exists). The production runner needs the
# owner's yes and a tracking ticket before this runs (AGENTS.md).
# The two new files come from SOURCE, the sandbox commit (PR 878), not from the working tree, so the script still installs
# exactly that version from a later checkout (three builders, 10 Dec, installs on top with install_three_builders.sh).
set -euo pipefail
SOURCE=24a174c15501e036a70950983f18f96be3bddda6

FROM_RUNNER=64dc69e700021541f307f4013c887f230217b4c80f6190e18f198deb48fdce26
FROM_COMMANDS=6c0efda054d86d0879cf09fda63437d0e404b9aae5b9c02def2471269a13fbe8
TO_RUNNER=c5bdb60fdb89d951f3bc12d6bf5766a8df7c293ae8f0099e40a8c5fe2be6e87d
TO_COMMANDS=2bc4833e3971f87d31e83c883725c032b01ae3cd94fe42a219e1a277da64ab65
TO_PYTEST=9a740d5575bb6631a7bf610b9302151fed3579828bd83f2675155a7c8e36455a
# Earlier builder-tests versions already installed somewhere (commands.py:builder_pytest.py, runner.py as TO_RUNNER):
# v0.2 (both runners, 9 Dec) and v0.3, git read rules (the staging runner, 9 Dec). They get the new two files only.
EARLIER=(792219d1d1ccd4d457dfd7f932d00eb1113b07f4b6de4e08213cdb4fc3f8cbcd:4b3321c2a0bb0604f692ac19b4c6e541816458017c0633424b1273d952bc5f4b
         d4571afdd0a600d66d4901dffd258e3c1cf2c286d7541ce68568b09a2db5cff6:4b3321c2a0bb0604f692ac19b4c6e541816458017c0633424b1273d952bc5f4b)

which=${1:-}; shift || true
mode=install
for a in "$@"; do case $a in --restore) mode=restore;; --check) check=1;; --no-restart) norestart=1;; *) echo "unknown option $a"; exit 2;; esac; done
case $which in dev|prod) ;; *) echo "usage: install_builder_tests.sh dev|prod [--check] [--restore] [--no-restart]"; exit 2;; esac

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

[[ -d $pkg ]] || { say "no installed runner at $pkg"; exit 1 }
busy && { say "the runner holds a job now: try again later; nothing changed"; exit 1 }
have=("$(sha $pkg/runner.py)" "$(sha $pkg/commands.py)" "$(sha $pkg/builder_pytest.py)")
new_state=($TO_RUNNER $TO_COMMANDS $TO_PYTEST)
old_state=($FROM_RUNNER $FROM_COMMANDS absent)
earlier() { [[ $1 == $TO_RUNNER && ${EARLIER[(Ie)$2:$3]} -gt 0 ]] }     # runner, commands, builder_pytest hashes

if [[ $mode == restore ]]; then
  [[ ${have[*]} == ${new_state[*]} ]] || { say "installed files are not this script's result; nothing changed"; exit 1 }
  backups=($root/backup-builder-tests-*(N/))
  backup=${backups[-1]:-}
  kept=("$(sha $backup/runner.py)" "$(sha $backup/commands.py)" "$(sha $backup/builder_pytest.py)")
  [[ -n $backup ]] && { [[ ${kept[*]} == ${old_state[*]} ]] || earlier ${kept[@]} } \
    || { say "no sound backup found; nothing changed"; exit 1 }
  [[ -n ${check:-} ]] && { say "would put back $backup"; exit 0 }
  cp -p $backup/runner.py $pkg/runner.py; cp -p $backup/commands.py $pkg/commands.py
  if [[ -f $backup/builder_pytest.py ]]; then cp -p $backup/builder_pytest.py $pkg/builder_pytest.py; else rm -f $pkg/builder_pytest.py; fi
  say "put back $backup"
else
  [[ ${have[*]} == ${new_state[*]} ]] && { say "already installed; nothing to do"; exit 0 }
  [[ ${have[*]} == ${old_state[*]} ]] || earlier ${have[@]} \
    || { say "installed files are not the expected version (runner ${have[1][1,12]}, commands ${have[2][1,12]}, builder_pytest ${have[3][1,12]}); nothing changed"; exit 1 }
  tmp=$(mktemp -d); trap 'rm -rf $tmp' EXIT
  mkdir -p $tmp/core/mc_delegation_runner $tmp/src; cp -p $pkg/runner.py $tmp/core/mc_delegation_runner/runner.py
  for f in commands.py builder_pytest.py; do
    git -C $repo show ${SOURCE}:core/mc_delegation_runner/$f > $tmp/src/$f 2>/dev/null || { say "commit $SOURCE is not in this checkout; nothing changed"; exit 1 }
  done
  [[ $(sha $tmp/src/commands.py) == $TO_COMMANDS && $(sha $tmp/src/builder_pytest.py) == $TO_PYTEST ]] \
    || { say "the files of $SOURCE are not the reviewed ones; nothing changed"; exit 1 }
  [[ ${have[1]} == $TO_RUNNER ]] || (cd $tmp && patch -p1 -s --no-backup-if-mismatch < $repo/scripts/mc_host/patches/builder_runs_tests_runner.patch)
  [[ $(sha $tmp/core/mc_delegation_runner/runner.py) == $TO_RUNNER ]] || { say "the patched runner.py is not the tested one; nothing changed"; exit 1 }
  [[ -n ${check:-} ]] && { say "would install builder_pytest.py ${TO_PYTEST[1,12]}, commands.py ${TO_COMMANDS[1,12]}, runner.py ${TO_RUNNER[1,12]}, then restart $label"; exit 0 }
  backup=$root/backup-builder-tests-$(date +%Y%m%dT%H%M%S); mkdir -m 700 $backup
  cp -p $pkg/runner.py $pkg/commands.py $backup/; [[ -f $pkg/builder_pytest.py ]] && cp -p $pkg/builder_pytest.py $backup/
  put_back() {
    trap - ERR; set +e
    cp -p $backup/runner.py $pkg/runner.py; cp -p $backup/commands.py $pkg/commands.py
    if [[ -f $backup/builder_pytest.py ]]; then cp -p $backup/builder_pytest.py $pkg/builder_pytest.py; else rm -f $pkg/builder_pytest.py; fi
    chmod -R u+rwx $pkg/*.new(N) 2>/dev/null; rm -rf $pkg/*.new(N)
    say "a step failed: the old files are back, nothing else changed"
  }
  trap 'put_back; exit 1' ERR
  for f in builder_pytest.py commands.py; do cp $tmp/src/$f $pkg/$f.new; chmod 644 $pkg/$f.new; mv $pkg/$f.new $pkg/$f; done
  cp $tmp/core/mc_delegation_runner/runner.py $pkg/runner.py.new; chmod 644 $pkg/runner.py.new; mv $pkg/runner.py.new $pkg/runner.py
  have=("$(sha $pkg/runner.py)" "$(sha $pkg/commands.py)" "$(sha $pkg/builder_pytest.py)")
  [[ ${have[*]} == ${new_state[*]} ]] || false
  trap - ERR
  say "installed; old files kept in $backup"
fi

[[ -n ${norestart:-} ]] && { say "files changed, not restarted"; exit 0 }
busy && { say "a job started meanwhile: files are changed, restart $label once it is idle"; exit 1 }
launchctl kickstart -k gui/$(id -u)/$label
sleep 5
say "restarted: $(launchctl list | grep $label)"
