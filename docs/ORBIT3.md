# Orbit Bridge 3.0.0 · Usage update

This repository distributes the desktop bridge only. The iPhone and Watch apps are separate. Use Orbit 3 for the new approval and activity views. The mobile build and live background delivery have not been verified end to end.

## Codex usage

This revision reads account rate limits and daily token totals through the local Codex app server. It also aggregates token counters from local session logs when available. Only counters and model names are used for the usage breakdown. Account totals and computer-local activity have different scopes. Missing readings appear as dashes. Use the matching Orbit 3.0.0 mobile build 11 or later.

Existing paired Mac installations of Bridge 3.0 can run `bash Upgrade-Orbit.command` from the extracted folder. This backs up the previous bridge scripts, keeps pairing and hooks, restarts the service and restores the previous version if the new one does not start. Use the normal installer for first-time setup. Windows users should preserve their .state directory and replace the program files while the bridge is stopped.

## Pairing and opt-in

1. Download and extract the ZIP for your computer. Use a trusted network. Back up your existing installation before replacing files.
2. On a test Mac with no competing bridge on port 8765, run `bash install.sh --codex-only` from the extracted Orbit-Bridge folder for a new Codex setup or an upgrade that preserves existing Claude settings. For dual use, run `bash install.sh`, then `bash install.sh --codex`. To opt into Claude turn alerts as well, run `python3 ~/.claude-watch/orbit_hooks.py install Claude`. The regular installer also adds the Claude permission and quota integration. Back up an existing bridge and its configuration before testing an upgrade.
3. On Windows, start the packaged bridge with START.bat and use the bundled virtual environment to run `python orbit_hooks.py install Codex` from the Windows folder. The adapter uses the existing port file and pairing key. The optional Claude Stop hook uses `python orbit_hooks.py install Claude`.
4. Review the command and trust the intended hooks in Codex before testing a new session. Installation alone does not establish trust. The adapter updates the current user's CODEX_HOME/hooks.json and uses the Python interpreter that invoked it. It does not sign into ChatGPT or change sandbox policy. An environment that does not expose PermissionRequest cannot be controlled by this adapter.
5. Pair in Orbit's AI tab using the existing Claude-labelled QR code. Check the computer name, refresh time and connection status. The provider selector filters activity and history. Pending requests always remain visible. Choose among simultaneous requests via the iPhone menu or the Watch cycle button.

## Boundaries and expected behavior

- Codex Bash and apply_patch requests use a 90-second window. Inspect the command in Orbit. Unsupported tools, suspicious secret markers, invisible controls, empty commands and commands over 900 UTF-8 bytes fall back to the native flow. Detection is heuristic. Never put credentials in commands. Hooks only run where the host asks for approval. A different hook can still deny an operation.
- The adapter signs the local request and checks the response against a unique nonce and the decision. The bridge accepts one boolean decision per outstanding ID. Local HTTP uses the existing pairing token. Use only a trusted private LAN. The relay transports encrypted state and decisions. Codex and turn alerts open the app without lock-screen approval buttons.
- A receipt confirms the computer bridge accepted a decision. It does not imply command execution or success. Relay submission only queues a decision. A matching request ID and decision in recent history confirm delivery. Check the computer if unconfirmed after 35 seconds.
- Stop reports the end of a turn, including turns with errors. Orbit only sends project and provider metadata for this event. The last 12 turn records are held in memory. Claude quotas are separate from Codex. No Codex quota estimate is shown.

## Verification and rollback

To test, verify a harmless command that prompts on the target Codex client. Approve on Watch, deny a different request on iPhone, then wait out a third. Repeat with Wi-Fi off on the phone. Check a second device cannot change an answered request. Verify Claude and Codex end events, notification routing, locked phone privacy, unavailable bridge fallback, LAN recovery and music playback controls. Test Windows separately.

To disable the new hooks, run the same adapter from its installed location with `remove Codex` and, if enabled, `remove Claude`. Restart the relevant AI sessions. This keeps pairing and the original Claude approval integration. To revert binaries, restore the saved bridge. Do not use the full uninstall option to roll back an upgrade because it removes the pairing directory.
