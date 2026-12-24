# Security Policy

## Reporting a vulnerability

**Please do not open a public issue for a security problem.** Report it privately
through GitHub's [private vulnerability reporting][advisory] (the *Security* tab →
*Report a vulnerability*), or by email to **jjamesmartiin@gmail.com**.

Include, as far as you can:

- what the issue is and the impact you believe it has,
- the version or commit you tested (`vt --version`, or the tag),
- your OS and how the app was installed (AppImage, Nix, Windows EXE, source),
- a reproduction, if one is practical.

You can expect an acknowledgement within a few days. This is a
maintainer-run project, so please allow reasonable time before disclosing
publicly.

## Scope

Voice Transcriber runs entirely on your machine — there is no server component,
no account, and no telemetry. The threat model that matters is therefore local:

| In scope | Notes |
| :--- | :--- |
| **The control endpoint** | A UNIX socket in `$XDG_RUNTIME_DIR`, owner-only (`0600`), or on native Windows a token-authenticated `127.0.0.1` TCP listener whose per-user endpoint file carries host/port/token. Anything that lets another local user issue verbs, read transcripts, or take over the engine is a vulnerability. |
| **Synthetic input on Linux** | The app reads `/dev/input/event*` and writes to `/dev/uinput`. A path that lets unprivileged code escalate through either is in scope. |
| **Log and state files** | Settings, stats, meeting transcripts, opt-in dictation history (audio and text) and logs are written under the per-user data dir (DEBUG logs contain dictated text). World-readable sensitive files are in scope. |
| **The model download path** | Weights arrive over the network from a GitHub release. A missing or bypassable integrity check is in scope. |

Only the latest release is supported.

## Out of scope

- Vulnerabilities in the upstream model weights or in PyTorch/`transformers`
  (report those upstream — though a *packaging* problem here is in scope).
- Anything that requires an attacker to already control your user account.
- The obvious-but-intended capability: **this app types what you say into the
  focused window, and reads global hotkeys.** That is the product. Misuse by
  software already running as you, or dictating something you did not mean to
  dictate, is not a vulnerability.
- Denial of service from physically disconnecting your own microphone.

## Design notes that are deliberate, not bugs

- The control socket is **not** authenticated beyond filesystem permissions.
  Any process running as you can drive the engine — this is by design, and the
  same trust boundary as your shell.
- Requests that are malformed or hostile must never take the engine down; the
  server catches them per-connection. If you find one that does, that *is* a
  bug worth reporting.
- Native Windows uses a token-authenticated loopback TCP control endpoint
  instead of `AF_UNIX` (stock CPython does not expose `socket.AF_UNIX` there).
  Its endpoint file relies on the per-user temp directory for privacy (POSIX
  mode bits do not set Windows ACLs); a world-readable endpoint file, a
  non-loopback bind, or an authentication bypass is in scope.

[advisory]: https://github.com/jjamesmartiin/voice-transcriber/security/advisories/new
