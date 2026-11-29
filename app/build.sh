#!/bin/zsh
set -euo pipefail
here=${0:A:h}
app="$HOME/Applications/Nod.app"
mkdir -p "$app/Contents/MacOS"
cp "$here/Info.plist" "$app/Contents/Info.plist"
cc -O2 -o "$app/Contents/MacOS/nod-launcher" "$here/launcher.c"
codesign --force -s - "$app"
echo "built $app"
