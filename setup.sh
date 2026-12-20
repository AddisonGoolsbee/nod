#!/bin/zsh
# Idempotent per-machine setup: Python env, face model, Nod.app, the nod command and its LaunchAgent.
set -euo pipefail
here=${0:A:h}
model="$here/models/face_landmarker.task"
model_url=https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/latest/face_landmarker.task

path=($HOME/.local/share/mise/shims $HOME/.local/bin /opt/homebrew/bin $path)
uv=$(command -v uv || true)
if [[ -z $uv ]]; then
  echo "nod setup: uv not found; install it (https://docs.astral.sh/uv/) and rerun $here/setup.sh" >&2
  exit 1
fi
(cd "$here" && "$uv" sync --frozen --quiet)

if [[ ! -s $model ]]; then
  mkdir -p "$here/models"
  curl -sSfLo "$model.part" "$model_url" && mv "$model.part" "$model"
fi

mkdir -p "$HOME/.local/bin"
ln -sfn "$here/bin/nod" "$HOME/.local/bin/nod"

app="$HOME/Applications/Nod.app"
stamp="$HOME/.cache/nod/app-source.sha"
want=$(cat "$here/app/launcher.c" "$here/app/Info.plist" | shasum -a 256 | cut -d' ' -f1)
if [[ ! -d $app || ! -f $stamp || $(<$stamp) != $want ]]; then
  "$here/app/build.sh"
  mkdir -p "${stamp:h}"
  print -r -- $want > "$stamp"
  echo "nod setup: rebuilt Nod.app; enable it again in Privacy & Security > Accessibility"
fi

label=com.adgoolsb.nod
plist="$HOME/Library/LaunchAgents/$label.plist"
agent=$(sed "s|{HOME}|$HOME|g" "$here/launchd/$label.plist")
if [[ ! -f $plist || $(<$plist) != $agent ]]; then
  mkdir -p "${plist:h}"
  print -r -- $agent > "$plist"
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
fi
launchctl enable "gui/$(id -u)/$label"
launchctl print "gui/$(id -u)/$label" >/dev/null 2>&1 || launchctl bootstrap "gui/$(id -u)" "$plist"
