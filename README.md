# nod

Webcam face gestures mapped to scroll, keys and clicks on macOS, using MediaPipe face landmarks and blendshapes.

- Bindings: `config.toml`, applied live on save. Default: purse lips right to scroll down, left to scroll up. Pause from the menu bar or `nod toggle`; no gesture pauses (Addison removed the pucker pause 2026-12-01). Pausing turns the camera off (CPU drops to about 0.5%); it stays on only while `nod measure` runs or if a `toggle` trigger is configured, since that gesture needs the camera to resume.
- Runs as a menu bar app (smiley icon) from the LaunchAgent `com.adgoolsb.nod`: starts at login, relaunches after a crash, stays stopped after Quit. The first start after a boot comes up paused with the camera off (`~/.cache/nod/boot` holds the boot time it last saw); later starts in the same boot come up active. The menu has pause, recenter, camera preview, edit gestures, log and a Start at Login toggle.
- Commands: `nod start | stop | restart | status | toggle | recenter | log`. `nod debug sigA sigB` logs live signal values 4 times a second, `nod debug off` stops it.
- Setup: `setup.sh` builds the venv, downloads the gitignored face model, builds `~/Applications/Nod.app`, links `~/.local/bin/nod` and installs the LaunchAgent. Each Mac then needs Nod enabled once in Privacy & Security > Accessibility, and answers the Camera prompt on first start.
- Nod.app owns the Camera and Accessibility grants, so they don't depend on the terminal. Changing `app/launcher.c` or `app/Info.plist` rebuilds it with a new signature and macOS needs both grants again; Python changes never do.
- Cost on an M3 Pro at fps 10 (2026-12-01): about 23% of one core, 283 MB memory, energy impact about 23. Almost all of it is the face model on CPU. Lower `fps` to trade responsiveness for CPU; scrolling itself runs at 120 Hz either way.
