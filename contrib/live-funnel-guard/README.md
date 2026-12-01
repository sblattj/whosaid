# live-funnel-guard

`whosaid live serve --funnel PORT` turns Tailscale Funnel off on every normal way out:
the call ending, going idle, `--max-hours`, Ctrl-C, SIGTERM, SIGHUP, an error. A `kill -9`
or a crash skips all of those, and the Funnel would stay public.

`whosaid live funnel-guard` covers that case. While serve has Funnel on, it keeps
`~/.config/whosaid/live-funnel.json` (pid and port). The guard reads that file. If the pid
is gone it runs `tailscale funnel --https=PORT off` and deletes the file. With no file, or
with the serve still alive, it does nothing.

Run it every 5 minutes with launchd:

```sh
sed "s#__WHOSAID__#$(command -v whosaid)#; s#__HOME__#$HOME#" \
  dev.whosaid.live-funnel-guard.plist > ~/Library/LaunchAgents/dev.whosaid.live-funnel-guard.plist
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/dev.whosaid.live-funnel-guard.plist
```

Remove it:

```sh
launchctl bootout "gui/$(id -u)/dev.whosaid.live-funnel-guard"
rm ~/Library/LaunchAgents/dev.whosaid.live-funnel-guard.plist
```

The guard only acts on a Funnel that `live serve` opened (the state file). It never touches
a Funnel you set up by hand.
