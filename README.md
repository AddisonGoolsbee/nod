# nod

Webcam face gestures mapped to scroll, keys and clicks on macOS, using MediaPipe face landmarks and blendshapes. Lives in the shared config layer, so it syncs to every Mac.

- Bindings: `config.toml`, applied live on save. Default: purse lips right to scroll down, left to scroll up. Pause from the menu bar or `nod toggle`; no gesture pauses (Addison removed the pucker pause 2026-12-01).
- Commands: `nod start | stop | restart | status | toggle | recenter | log`. `nod start --preview` or `--debug --watch a,b` shows live signal values.
- Setup: `setup.sh` (run by post-sync) builds the venv, downloads the gitignored face model and builds `~/Applications/Nod.app`. Each Mac then needs Nod enabled once in Privacy & Security > Accessibility, and answers the Camera prompt on first start.
- Nod.app owns the Camera and Accessibility grants, so they don't depend on the terminal. Changing `app/launcher.c` or `app/Info.plist` rebuilds it with a new signature and macOS needs both grants again; Python changes never do.
- Cost: about 30% of one core at 10 fps on an M3 Pro, mostly the face model on CPU. Lower `fps` to trade smoothness for CPU.
