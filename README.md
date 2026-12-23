# OpenMediaVault Browser Terminal 0.3.0

A community plugin for OpenMediaVault 8.8.2 through 8.x. It runs interactive root Bash sessions through the existing OMV web server and authenticated RPC. No additional TCP port, SSH server, external site or runtime download is required.

## Upgrade and install

**Finish any running jobs in 0.2.x before installing.** Restarting the old broker during installation ends its shells. The old PTYs cannot be migrated. The same package name and database are used for an in-place upgrade, preserving presets and saved history.

1. Check the server version with `dpkg-query -W openmediavault`. Copy the package to the server using an existing trusted transfer method such as an SMB share.
2. From the server console or another administrative session outside the plugin, switch to the directory containing the package and run `sudo apt install ./openmediavault-browser-terminal_0.3.0-1_all.deb`. Omit sudo if already root. This updates the Workbench menu and restarts the broker and OMV engine.
3. Reload OMV, then choose **Services → Browser Terminal → Open Browser Terminal**. If an old tab was open, reload it before using the terminal. The terminal view runs on the same OMV origin in the same tab.

## Running a transfer

- Choose **New session** once. Start your usual rclone command with `--progress` and wait for output to confirm that the transfer has started.
- **Detach**, switching sessions, closing the browser and OMV login expiry all leave the session running without an idle deadline. A disconnected session continues to drain output. It does not answer interactive prompts.
- Sign in with the same OMV account. Select **Sessions** and click the row marked **Resume** with the matching shell PID and start time. The most recent 1 MiB of raw output is replayed, followed by live output. Use a separate log for a full record.
- **End session** asks for confirmation and stops the shell and jobs still in its systemd unit. Exiting Bash also ends the session. Ctrl+C normally interrupts the foreground command. A completed command leaves the shell available.
- Up to four shells can stay open per account. End unused shells to release their slots. Reopening the terminal page does not allocate another shell automatically.

Each new shell runs in its own systemd service. Restarting the 0.3 broker or the OMV web engine leaves those services running. After a broker restart, reload the page to renew the request token. This feature does not restart a failed command. Shutdown, reboot, stopping the individual session service, removing the plugin, host failures or resource exhaustion can end a session. No automatic startup of previous jobs is configured.

## Access and command data

Only OMV administrators can use the RPC. All administrators can see session metadata. The plugin limits viewing output, input and termination to the OMV username that opened the shell. Tabs using the same username share control. This is a UI and RPC safeguard. Every administrator with a shell has full root access to the host. Use HTTPS and grant access only to trusted people.

A sidebar item fills the command field for review. **Send + Enter** sends one line to the foreground program. Make sure the shell is at a prompt. **Save preset** creates or replaces the named preset. **Frequent** shows up to 30 commands used at least twice. **History** shows 200 recent entries from up to 2,000 stored per account. Bash reports commands at the next prompt. Other shells and interactive tools have their own history behavior.

Presets and command data live in `/var/lib/omv-browser-terminal/commands.sqlite3`. A leading space suppresses Bash history for a command. The plugin skips some common secret-bearing arguments when saving new history. This is best effort, especially for multi-line commands. Avoid secrets in arguments or presets. Use a protected rclone configuration. **Clear history** removes stored history for the current account. It does not clear Bash memory, presets, scrollback, old backups or logs.

## Architecture and operations

The web client uses `/rpc.php` with the authenticated username supplied by the OMV engine. A per-user request token and private Unix sockets protect the local API. Passive polling requests do not extend the OMV login. The broker starts a separate `omv-browser-terminal-session@<id>.service` for each PTY and discovers running sessions from their private runtime directories. Worker lifetime is independent of HTTP requests. Only a bounded output buffer is kept in memory. Reconnecting does not resend previous commands.

For diagnostics, check `systemctl status omv-browser-terminal.service`, `systemctl list-units 'omv-browser-terminal-session@*.service'`, `journalctl -u omv-browser-terminal.service` and `journalctl -u openmediavault-engined.service`. Reload the browser if the installed version changed. Removing with `sudo apt remove openmediavault-browser-terminal` stops all plugin sessions. The command database is retained.

## Build and verification

Build offline from the source directory with `bash packaging/build.sh` on a Debian system with dpkg-deb. Output is in `dist/`. The xterm.js and fit distributions are bundled under `web/` with their licenses in `web/vendor/`. The npm lockfile records their versions.

Run `npm test` on Linux with Node.js, Python 3 and Bash, and `php tests/test_rpc.php` with PHP CLI. The local rclone test requires rclone. Tests use temporary directories and the current user's shell. The worker test harness uses pipes to exercise PTYs independently of systemd. The Unix socket test is skipped if the environment forbids sockets. PHP tests stub the OMV context and socket. Check unit syntax with `systemd-analyze verify --man=no packaging/omv-browser-terminal*.service`.

A full installation test requires an OMV 8 host. Before a long transfer, use a disposable session to run `echo $$; for i in {1..40}; do date; sleep 60; done`. Detach and reconnect after 31 minutes. Check the same PID and later timestamps. On a test host, restart just the broker from another console, reload OMV and resume the same session. End the test session and confirm that other sessions remain available.
