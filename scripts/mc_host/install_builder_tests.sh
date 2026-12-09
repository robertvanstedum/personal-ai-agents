#!/bin/zsh
# install_builder_tests.sh dev|prod [--restore] [--check] [--no-restart]
#
# Lets a delegated Claude Code build run the repository's tests on one of the Mac's version 1 delegation runners
# (docs/specs/builder_runs_tests_2026-12-09.md). It changes exactly two files in the installed bundle:
#   core/mc_delegation_runner/commands.py   replaced by this commit's file
#   core/mc_delegation_runner/runner.py     patched with patches/builder_runs_tests_runner.patch (four lines)
# The installed runner.py is not main's (it still opens draft pull requests), so it is patched, not replaced. Both
# files must have the exact hashes below before anything changes; the results must have the hashes after. Anything
# else stops the script with nothing changed. The old files go to <runner>/backup-builder-tests-<time>/.
#
#   --check    says what it would do and changes nothing
#   --restore  puts the newest backup back (only if the installed files are exactly this script's result)
#   --no-restart  changes the files only (tests; or restart the runner yourself while it is idle)
#
# The runner is restarted only while it holds no job (its work folder is empty); otherwise the script stops and
# changes nothing. The production runner needs the owner's yes and a tracking ticket before this runs (AGENTS.md).
set -euo pipefail

FROM_RUNNER=64dc69e700021541f307f4013c887f230217b4c80f6190e18f198deb48fdce26
FROM_COMMANDS=6c0efda054d86d0879cf09fda63437d0e404b9aae5b9c02def2471269a13fbe8
TO_RUNNER=c5bdb60fdb89d951f3bc12d6bf5766a8df7c293ae8f0099e40a8c5fe2be6e87d
TO_COMMANDS=bc30032017201b5b0c28320aa31bf2a5afa7d76ee1418fdb61febf81ff1d5579

which=${1:-}; shift || true
mode=install
for a in "$@"; do case $a in --restore) mode=restore;; --check) check=1;; --no-restart) norestart=1;; *) echo "unknown option $a"; exit 2;; esac; done
case $which in dev|prod) ;; *) echo "usage: install_builder_tests.sh dev|prod [--restore] [--check]"; exit 2;; esac

repo=${0:A:h:h:h}
root=$HOME/minimoi-runtime/runner-$which
pkg=$root/bundle/core/mc_delegation_runner
label=ai.minimoi.delegation-runner.$which
sha() { shasum -a 256 "$1" | cut -c1-64 }
say() { echo "[$which] $*" }

[[ -d $pkg ]] || { say "no installed runner at $pkg"; exit 1 }
[[ -z "$(ls -A $root/work 2>/dev/null)" ]] || { say "the runner holds a job now (work folder not empty): try again later; nothing changed"; exit 1 }
have_r=$(sha $pkg/runner.py); have_c=$(sha $pkg/commands.py)

if [[ $mode == restore ]]; then
  [[ $have_r == $TO_RUNNER && $have_c == $TO_COMMANDS ]] || { say "installed files are not this script's result; nothing changed"; exit 1 }
  backup=$(ls -d $root/backup-builder-tests-* 2>/dev/null | sort | tail -1)
  [[ -n $backup && $(sha $backup/runner.py) == $FROM_RUNNER && $(sha $backup/commands.py) == $FROM_COMMANDS ]] \
    || { say "no sound backup found; nothing changed"; exit 1 }
  [[ -n ${check:-} ]] && { say "would put back $backup"; exit 0 }
  cp -p $backup/runner.py $pkg/runner.py; cp -p $backup/commands.py $pkg/commands.py
else
  if [[ $have_r == $TO_RUNNER && $have_c == $TO_COMMANDS ]]; then say "already installed; nothing to do"; exit 0; fi
  [[ $have_r == $FROM_RUNNER && $have_c == $FROM_COMMANDS ]] \
    || { say "installed files are not the expected version (runner ${have_r[1,12]}, commands ${have_c[1,12]}); nothing changed"; exit 1 }
  [[ $(sha $repo/core/mc_delegation_runner/commands.py) == $TO_COMMANDS ]] || { say "this checkout's commands.py is not the reviewed one"; exit 1 }
  tmp=$(mktemp -d); trap 'rm -rf $tmp' EXIT
  mkdir -p $tmp/core/mc_delegation_runner; cp -p $pkg/runner.py $tmp/core/mc_delegation_runner/runner.py
  (cd $tmp && patch -p1 -s --no-backup-if-mismatch < $repo/scripts/mc_host/patches/builder_runs_tests_runner.patch)
  [[ $(sha $tmp/core/mc_delegation_runner/runner.py) == $TO_RUNNER ]] || { say "the patched runner.py is not the tested one; nothing changed"; exit 1 }
  [[ -n ${check:-} ]] && { say "would install: runner.py ${TO_RUNNER[1,12]}, commands.py ${TO_COMMANDS[1,12]}, then restart $label"; exit 0 }
  backup=$root/backup-builder-tests-$(date +%Y%m%dT%H%M%S); mkdir -m 700 $backup
  cp -p $pkg/runner.py $pkg/commands.py $backup/
  cp $tmp/core/mc_delegation_runner/runner.py $pkg/runner.py.new; mv $pkg/runner.py.new $pkg/runner.py
  cp $repo/core/mc_delegation_runner/commands.py $pkg/commands.py.new; mv $pkg/commands.py.new $pkg/commands.py
  chmod 644 $pkg/runner.py $pkg/commands.py         # as installed
  say "old files kept in $backup"
fi

[[ -n ${norestart:-} ]] && { say "files changed, not restarted"; exit 0 }
[[ -z "$(ls -A $root/work 2>/dev/null)" ]] || { say "a job started meanwhile: files are changed, restart $label once it is idle"; exit 1 }
launchctl kickstart -k gui/$(id -u)/$label
sleep 5
say "runner.py $(sha $pkg/runner.py | cut -c1-12), commands.py $(sha $pkg/commands.py | cut -c1-12); $(launchctl list | grep $label)"
