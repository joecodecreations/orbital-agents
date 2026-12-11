# Orbital Browser Toggle

A switch that pauses and resumes the Orbital Agents Browser Controller: in the macOS menu bar (this
folder) and in the Windows / Linux tray (`python -m orbital.browser.toggle`).

While a machine is paused, nothing reaches its Chrome. Agents that use `BrowserClient` or
`orbital browser` wait and carry on where they were once it is resumed; the scheduler keeps that
machine's browser jobs queued and starts them on resume. Other callers get HTTP 423 "paused".

Each machine's switch lives in its own bridge, so a pause outlives restarts, and any joined machine can
flip any other machine's switch: that is how you clear a pause left on somewhere you are not.

## The menu

- **This Mac**: Running or Paused (how long, by whom, when a timed pause ends), Pause / Resume, Pause For
  15 min to 12 h.
- **Other Machines**: every joined machine with a browser: Running, Paused, Offline, or Needs update.
  Each has Pause, Pause For and Resume.
- **Pause All Machines**, **Resume All Machines (unstick)**.

The icon: a globe while running, an orange pause icon and "Paused" while this Mac is paused, an
outlined pause icon when only another machine is paused, a crossed globe when the bridge is down.

On Windows the tray icon does the same; left-click pauses or resumes this PC, right-click opens the menu.

## Install

macOS (needs Xcode or the command line tools):

```bash
apps/browser-toggle/scripts/install.sh       # build, copy to ~/Applications, start at login
```

It runs as the `browser-toggle` service (LaunchAgent `io.orbitalagents.browser-toggle`); Quit keeps
it closed until the next login. `ARCHS="arm64 x86_64" scripts/build.sh` builds a universal app, which
another Mac can install with `scripts/install.sh --no-build` after copying `build/`.

Windows: `pip install -e ".[toggle]"` (setup.ps1 does it), then `orbital services install browser-toggle`
(a Task Scheduler task at sign-in). Linux: set `browser.toggle = true` first.

Turn it off on a machine with `browser.toggle = false` in config.toml.

## From a terminal

```bash
orbital browser paused                                  # every machine's switch
orbital browser pause [--for 30m] [--reason TEXT]       # this machine
orbital browser --node studio-mac resume                # another machine
orbital browser resume --all                            # unstick everything
```

`swift scripts/show-menu.swift 5` opens the running app's menu for 5 seconds (screenshots, checks).
