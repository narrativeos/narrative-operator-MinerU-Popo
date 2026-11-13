#!/usr/bin/env sh
# Update MinerU-Popo without starting the API: the newest code (git pull, when this folder is a git clone), then what
# ./setup.sh does before a start - the packages (requirements*.txt of the new code), the model files (only when a
# piece is missing) and the settings. The documents already processed, the task queue and the model weights are not
# touched. A service that was RUNNING is restarted with the new code: stopped, then started again in the background
# (its output: logs/service.log, ./stop.sh stops it); a service that was not running stays stopped - start it with
# ./setup.sh. Options are passed on to it.
cd "$(dirname "$0")" || exit 1
# All of it in a function, read before it runs: the git pull below can change this very file.
main() {
  if [ -e .git ]; then
    if ! command -v git >/dev/null 2>&1; then
      echo "This folder is a git clone, but git is not installed: install it (sudo apt install git) or run"
      echo "\"git pull\" here yourself, then run ./update.sh again."
      exit 1
    fi
    echo "Getting the newest MinerU-Popo (git pull) ..."
    if ! git pull --ff-only; then
      echo
      echo "git pull did not succeed (the reason is above): nothing was updated. Files you changed here can stop it:"
      echo "\"git status\" lists them. To keep your edits and the new code anyway: git stash, ./update.sh, git stash pop."
      exit 1
    fi
  else
    echo "This copy of MinerU-Popo was not made with git, so it cannot fetch new files itself. Download the newest one:"
    echo "  https://gitea.jiulu.ltd/narrativeos/narrative-operator-MinerU-Popo (zip / git clone)"
    echo "and run ./setup.sh in it: it finds models/, outputs/ and data/ where they are - nothing big is downloaded"
    echo "again. Checking this copy's packages and model meanwhile ..."
  fi
  exec sh ./setup.sh --update --restart "$@"
}
main "$@"
