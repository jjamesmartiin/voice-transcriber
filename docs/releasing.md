# Releasing

Runbook for cutting a release of voice-transcriber on GitHub
(`github.com/jjamesmartiin/voice-transcriber`).

> **The one thing that used to bite:** CI builds and attaches the AppImage
> **only**, and can never attach the ~2.8 GB of weights (a GitHub-hosted runner
> has no `dist/model/`). That used to mean uploading the weights by hand on
> *every* release. It no longer does: weights are addressed by **model
> revision**, not by app release, so a new version re-uses the existing bundle
> and uploads nothing. See [Where the weights live](#where-the-weights-live).

---

## TL;DR checklist

```bash
# 1. Bump the version across all versioned surfaces (see "Version bump" below).
#    flake.nix, src/voice_transcriber/tui.py, src/voice_transcriber/__init__.py,
#    tui-rs/src/main.rs, pyproject.toml, packaging/nix/package.nix,
#    packaging/linux/*.appdata.xml, scripts/generate_demo_gif.py

# 2. Verify the tree is green before tagging.
./scripts/test.sh
nix build .#vt-tui --no-link --print-out-paths

# 3. Commit, tag, push the tag. Pushing the tag is what creates the release.
git add -A && git commit -m "release: v1.3.1"
git tag v1.3.1
git push github main --tags        # remote 'github' == git@github.com:jjamesmartiin/voice-transcriber.git

# 4. Wait for the `release` workflow to finish. Nothing is built until its
#    `gate-tests` job has run `tests/shared` + `tests/linux`; it then creates the
#    Release and attaches vt-x86_64.AppImage, the Windows zip, the setup.exe,
#    REQUIREMENTS.txt and SHA256SUMS.txt. Watch it, or poll the release object:
nix develop --command gh release view v1.3.1

# 5. NOTHING TO DO FOR THE WEIGHTS OR THE llama-server BUNDLE. Each lives in
#    its own keyed bundle (model revision, upstream pin) and is re-published
#    only when that key changes — see "Where the weights live" and
#    "The pinned llama-server bundle".

# 6. Verify the release carries the release assets (see "Verifying a release").
```

---

## Version bump

The version string is duplicated and **not** derived from the git tag. Bump all
surfaces before tagging, or the AppImage/Windows bundle/UI/catalogue metadata will report a stale
version:

| File | What |
| :--- | :--- |
| `flake.nix` | `version = "1.3.1";` in the flake `outputs` let-block |
| `flake.nix` | `version = "1.3.1";` in the `pkgs.stdenv.mkDerivation` attrs |
| `src/voice_transcriber/tui.py` | `def __init__(self, app_version="1.3.1", ...)` |
| `src/voice_transcriber/__init__.py` | `__version__ = "1.3.1"` |
| `tui-rs/src/main.rs` | `const VERSION: &str = "1.3.1";` |
| `pyproject.toml` | `version = "1.3.1"` |
| `packaging/nix/package.nix` | `version = "1.3.1";` |
| `packaging/linux/*.appdata.xml` | a new `<release version="1.3.1" date="YYYY-MM-DD"/>` entry |
| `scripts/generate_demo_gif.py` | the hero GIF's `voice transcriber v1.3.1 active` banner (then regenerate the GIF) |

`tui-rs/Cargo.toml` tracks the Rust frontend (`vt-tui`) internal crate version (`0.1.0`) independently
and is not the app version.

Sanity check that nothing was missed:

```bash
python -m pytest tests/shared/test_version_consistency.py
```

---

## What CI does, and what it does not

`.github/workflows/release.yml` triggers on any pushed tag matching `v*`:

0. **Gate (`ubuntu-latest`)**: job `gate-tests` runs `nix develop --command python -m pytest tests/shared tests/linux -q`. Both build jobs declare `needs: gate-tests`, so a red test on the tag stops the run before anything is attached — no binary reaches a release that the shared tier did not pass against it. `ci.yml` also triggers on `v*` tags now (a `branches:` filter does not match a tag push), so the tag has a full three-OS matrix behind it as well; the gate exists because a release must not depend on another workflow having been triggered.
1. **Linux AppImage job (`ubuntu-latest`)**: installs Nix, runs `nix bundle --bundler github:ralismark/nix-appimage .#default` → `vt-x86_64.AppImage`, then generates `REQUIREMENTS.txt` and attaches both.
2. **Windows Standalone ZIP job (`windows-latest`)**: installs dependencies, executes `platforms/windows/build_offline.py --no-model`, zips `dist/VoiceTranscriber` → `VoiceTranscriber-windows-x86_64.zip`, then compiles `platforms/windows/installer.iss` with the preinstalled `ISCC.exe` → `VoiceTranscriber-windows-x86_64-setup.exe` (the same bundle, as one downloadable file; see the installer notes below).
3. `softprops/action-gh-release@v3` attaches the assets to the GitHub Release with `fail_on_unmatched_files: true`.
4. **Checksum job (`ubuntu-latest`)**: job `checksums` has `needs: [appimage, windows-exe]`. It `gh release download`s the three just-attached binaries, runs `sha256sum` over them into `SHA256SUMS.txt`, and attaches that file with the same pinned `softprops/action-gh-release`. It is a separate job rather than a step in a build job because the binaries are built on two different runners: only a job that can see all of them can write one digest file covering them. No new action is added — `gh` and `sha256sum` are preinstalled on the image.

A release carries the **app runtime only** — no weights, no config, no source
archive: GitHub attaches `Source code (zip)`/`(tar.gz)` to every tag by itself, so
building another one would be a duplicate. `REQUIREMENTS.txt` (see below) names
the bundles a build resolves. There is deliberately **no macOS artifact yet** —
see `docs/TODO.md`.

It uses no secrets. Its header comment states the weights are deliberately not
fetched in CI.

The AppImage is accepted by the AppImage catalogue because `.#default`
installs a `.desktop` entry and icons from `packaging/linux/`. nix-appimage's
`extra-files.sh` looks for `share/applications/*.desktop` whose `Exec=` basename
matches the bundled program (`vt`), copies the `Icon=` file in from
`share/icons/hicolor/`, and derives the AppDir's `.DirIcon` from it. When any of
that is missing it gives up silently and `appdir-lint.sh` then fails the whole
AppImage with `FATAL: .DirIcon is missing` (see
<https://github.com/AppImage/appimage.github.io/pull/8908>).
`tests/linux/test_appimage_packaging.py` pins the pieces.

`.github/workflows/ci.yml` is separate (it publishes nothing) and runs the
three-OS test matrix on branch pushes, `v*` tag pushes and PRs. `tests/shared/test_release_wiring.py`
pins the tag trigger, the gate and the checksum step, because no test run
executes a workflow.

**Consequences:**

- There is **no automated model upload**, by design and by omission — and none
  is needed. The workflow's `files:` glob does not include the weights, and the
  weights do not belong on a version tag at all; they live in their own bundle
  tag that changes only when `REVISION` does.
- CI *could not* build them even if the glob were widened: the GitHub-hosted
  runner has no Hugging Face cache and no `dist/model/`. Only the maintainer's
  machine does. (Widening the glob without also providing the files would make
  the release job fail on `fail_on_unmatched_files: true`.)
- **Windows standalone ZIP** is built in CI on `windows-latest`. When building locally on Linux/POSIX, PyInstaller cannot cross-compile Windows EXEs, so local Windows builds must run on a Windows host via `scripts\build.bat`.
- **The single-file installer** (`platforms/windows/installer.iss`, compiled by
  `ISCC.exe` in the Windows job) is a wrapper around that same bundle. Inno Setup
  6.3+ is preinstalled on the `windows-latest` runner, so nothing is installed in
  CI; the asset name is unversioned, so the app version is passed in as
  `/DAppVersion=` and the script refuses to build without it
  (`#ifndef AppVersion` → `#error`). The script has no `[UninstallDelete]`
  **by design**: weights, config and logs live under `%LOCALAPPDATA%\vt`, and a
  hand-placed `models\` directory can live inside `{app}` — deleting either on
  uninstall would throw away ~4 GB that the next install re-downloads.
  `tests/windows/test_windows_installer.py` pins all of that structurally,
  because neither this repo nor the Linux CI can compile an `.iss`.
- **It is deliberately not `PyInstaller --onefile`.** A true single-file exe
  unpacks the entire ~1.1 GB payload into a fresh `%TEMP%\_MEIxxxxxx` on every
  launch (nothing is cached between runs) and would also force the pinned
  `llama-server` set into the archive instead of beside the exe. An installer
  extracts once and the app then starts fast. See `platforms/windows/README.md`.

---

## The model assets

### Naming

```
cohere-transcribe-<revision>.part<N>.xz     # the weights
cohere-transcribe-<revision>.SHA256SUMS     # "<sha256>  <filename>" per part
```

with `<revision> = 499888924f5f1313b48ab0686c8f3a94178a4709` (the
`CohereLabs/cohere-transcribe-03-2026` HF revision).

Those assets are attached to the **shared prerequisites release**, not to an app
release and not to a tag of their own:

```
PREREQUISITES                              # every prerequisite, one release
```

Two parts by default, so each stays under GitHub's **2 GiB per-file** release
limit after xz compression.

### Why one shared tag, and what it costs

Every prerequisite a first run needs lives in that single release, so the
releases list carries one entry for all of them instead of one per model
revision. Safety does **not** come from the tag: it comes from the asset names,
which embed the revision, and from each bundle having its own manifest. The
client asks for `cohere-transcribe-<rev>.SHA256SUMS`, so a bundle for a different
revision 404s on its own manifest and is skipped rather than served in its
place — the property that made the old revision-derived tags safe survives.

What was traded away:

- **Per-revision isolation.** Old revisions' assets stay in the release for the
  older app versions that ask for them, so the release grows where the tag list
  used to. Deleting a superseded revision's parts breaks every app built against
  it — the same rule as bundle tags under "Which releases are disposable".
- **A tag rename as the publish forcing function.** Bumping a revision no longer
  renames anything, so nothing *forces* a fresh publish; a missing revision now
  surfaces as a 404 on its manifest. `scripts/publish_model_bundle.sh --build`
  is still the publish, and re-running it is idempotent.

The trade was made deliberately on 2026-10-13; the previous scheme (one tag per
revision, `model-<name>-<rev12>`) is in the git history, and the four tags it
produced were deleted at the same time, once the app that reads this release had
shipped.

### Where they already are

They are normally **already built and sitting in the working tree**:

- `dist/model/` — the ready-to-upload assets for all three model bundles
  (`cohere`, `s1-mini`, `diarization` parts, each with its `SHA256SUMS`)
- `dist/llama-server/` — the fetched upstream archive plus its manifest
- `models/cohere/` — the unpacked flat HF snapshot (~4.13 GB, gitignored)

`dist/` is gitignored, so it does not travel with a clone. It is a build output,
like `result/`, and can be stale — but the weights are versioned by content hash,
so they are only regenerated when the upstream model revision changes. This is
also the only remaining copy once a revision is deleted from the release, so
verify before uploading (and before deleting anything):

```bash
cd dist/model && sha256sum -c *.SHA256SUMS
cd ../llama-server && sha256sum -c *.SHA256SUMS
```

### Regenerating them (only when the model revision changes)

Usually you do not call this directly — `scripts/publish_model_bundle.sh --build`
runs it for you and then publishes. Its job: tar the flat model files plus the
Apache-2.0 `LICENSE`/`NOTICE`, split the tar into raw byte-range parts (a tar
concatenates cleanly across any byte boundary), xz-compress each part, write
`SHA256SUMS`, then **verify** by reassembling, extracting, and re-hashing
`model.safetensors` against the known HF blob hash.

```bash
# Auto-locates the snapshot in ~/.cache/huggingface/hub
nix develop --command python scripts/prepare_model_release.py --out dist/model

# Or point it at an explicit flat dir (e.g. an existing models/cohere)
nix develop --command python scripts/prepare_model_release.py \
  --model-dir models/cohere --out dist/model
```

Useful flags: `--parts N`, `--xz-level N` (default 6; 9 gains almost nothing on
weights), `--skip-verify` (don't). They pass straight through
`publish_model_bundle.sh --build`, so `-- --parts 3` works there too.

It refuses to finish if verification fails, so a green run is a publishable run.
Redistribution is legitimate because the model is Apache-2.0; the LICENSE +
NOTICE are bundled into the tar by the script and the license text lives at
`config/licenses/Cohere-Apache-2.0.txt` (git-tracked).

**Bumping the revision is a one-file change.** `REVISION` and
`SAFETENSORS_SHA256` live only in `src/model_download.py`.
`scripts/prepare_model_release.py` and `src/transcribe_cohere.py` import them
(previously all three held their own copy, which could drift silently), and
`tests/shared/test_model_download.py::test_model_revision_lives_only_in_model_download`
fails if either reintroduces one. Update the asset filename references in this
document as well, since those are prose.

---

## Publishing a new model revision

**Only when `REVISION` changes.** Prerequisites are keyed by model revision, so a
new app version is not a reason to run this — drop as many versions as you like
and upload nothing.

One command does the whole job — package *and* publish:

```bash
# 1. Show the plan without touching anything or running xz.
nix develop --command ./scripts/publish_model_bundle.sh --build --dry-run

# 2. Do it. Packaging is CPU-heavy; the upload is ~2.9 GB and happens once per
#    revision, not once per release.
nix develop --command ./scripts/publish_model_bundle.sh --build
```

Re-running is cheap and safe: the upload is **idempotent** (already-published
parts are skipped by comparing remote digests), so a dropped upload is fixed by
simply re-running. That is also how you answer "do I need to publish anything?"
— run it and watch for `already published`.

Omit `--build` to publish assets already sitting in `dist/model/`. Extra flags
go to the packaging step, e.g.
`./scripts/publish_model_bundle.sh --build -- --parts 3`.

The script reads `REPO_SLUG`, the spec's `bundle_tag` and `REVISION` straight out
of `src/voice_transcriber/model_download.py` (plus the release title and notes
from `src/voice_transcriber/releases.py`), so it cannot disagree with what the
client requests. It verifies the local parts against `SHA256SUMS` first, creates
the prerequisites release as a **prerelease** if it is missing (keeping it out of
`/releases/latest`, which is where the
AppImage is found), then:

1. uploads each part and re-reads its remote digest to confirm it landed,
2. **only then** uploads `SHA256SUMS`.

That order is the whole point. `SHA256SUMS` is what makes a bundle
*discoverable*: publishing it before the parts advertises weights that are not
there, which is exactly how a mid-upload bundle used to hijack the client. If
any part fails to verify, the script aborts **without** publishing the manifest,
so a half-uploaded bundle stays invisible instead of becoming a broken one.

Practical notes:

- **Auth** comes from your **system keyring** (secret-service), not from
  `~/.config/gh/hosts.yml` — that file has no token, which makes it look like
  you are logged out when you are not. Required scope is `repo`.
  Check with `nix develop --command gh auth status`.
- This is a multi-gigabyte upload, but only the first time a revision is
  published. On a slow link, run it somewhere with real bandwidth. `gh` does not
  resume a part; a dropped part is simply not registered and gets uploaded
  again.
- Do **not** hand-upload assets to an app release tag with
  `gh release upload`. Weights on a version tag are never read by the client and
  only create a second, unused home for them.
- If `nix run nixpkgs#gh` fails with `Truncated tar archive detected`, the
  cached `nixpkgs-unstable` channel tarball is corrupt. Clear it
  (`rm -rf ~/.cache/nix/tarball-cache*`) or just use the dev shell, which
  resolves from `flake.lock` and is unaffected.

---

## The pinned llama-server bundle

The Windows formatter backend runs a pinned, redistributable `llama-server`
build. Its single declaration home is
`src/voice_transcriber/llama_server_bundle.py`; the publisher reads every
constant back out of it, so the two cannot drift.

| | |
| :--- | :--- |
| Upstream | `ggml-org/llama.cpp` nightly `b11429` |
| Commit | `d81235049384534c167caea52b85a694f6103d14` |
| Asset | `llama-b11429-bin-win-cpu-x64.zip` — 19,398,918 bytes (~18.5 MiB), 51 files, ~47.2 MiB unpacked |
| SHA-256 | `1283323272b04cd07905816a597a0da810918102de958f4ff6f7bbaa70ed2efe` |
| Our copy | the shared `PREREQUISITES` release, tagged there as `llama-b11429-bin-win-cpu-x64.zip` with `llama-b11429-bin-win-cpu-x64.zip.SHA256SUMS` beside it |
| Attestation | <https://github.com/ggml-org/llama.cpp/attestations/52904614> |

**Why a nightly.** Upstream publishes no binary on its stable tags: the `v0.6.0`
release object carries exactly one asset, `nightly-tag.txt`, whose content is the
`b`-tag pointing at the *same commit*. Upstream's `docs/release.md` says
releases are not published to GitHub Releases, only nightly/development builds.
`b11429` is therefore the only coherent prebuilt pin, and it is the one matching
a tagged stable release rather than an arbitrary point on `master`. The binary
reports `0.6.0-dev` because nightlies are built with `LLAMA_BUILD_IS_DEV=ON` —
do not parse that as a version, and do not expect it to equal the tag.

**Cross-checking the download.** The pinned digest is recomputed locally and
agrees with the GitHub API's per-asset `digest` field; upstream also publishes
SLSA build provenance, which is an independent confirmation of the same value:

```bash
gh attestation verify --owner ggml-org llama-b11429-bin-win-cpu-x64.zip
```

**Publishing it** (`scripts/publish_llama_server_bundle.sh`) fetches
`UPSTREAM_URL`, verifies `ASSET_SHA256` **before touching GitHub**, adds it to
the shared prerequisites release (creating it with `releases.PREREQUISITES_TITLE`
/ `_NOTES` if it is missing), and uploads the archive first and its manifest last
— the same "the manifest makes a bundle discoverable" rule as the model weights.
The manifest is named after the archive rather than `SHA256SUMS`, because in a
shared release a bare `SHA256SUMS` reads as "the" checksum file for everything in
it. A digest mismatch, or a failed archive upload, aborts **without** publishing
the manifest. Re-running is idempotent (remote digests are compared),
`--dry-run` prints the plan and changes nothing, and the download is cached under
`dist/llama-server/`.

**This bundle is re-published only when the pin changes** — never per app
release. Bumping `PIN_TAG` / `PIN_COMMIT` / `ASSET_*` in
`llama_server_bundle.py` renames `BUNDLE_TAG`, which is what forces a fresh
publish; every app release in between resolves the same tag.

**Licence notices.** Redistributing the archive creates four obligations, all
recorded in `config/licenses/LlamaServer-LICENSES.txt` and summarised in
`LlamaServer-NOTICE.txt`: llama.cpp/ggml (MIT), cpp-httplib (MIT, statically
compiled), BoringSSL (Apache-2.0, statically linked; fetched from its pinned tag
because it is not in the llama.cpp repo) and the LLVM OpenMP runtime
(Apache-2.0 WITH LLVM-exception). Only `LICENSE-LLVM-OpenMP` travels inside the
archive; the other three are ours to supply. The archive also omits the
Microsoft VC++ runtime, which is a machine prerequisite rather than something we
may copy.

---

### Release ordering, and what the release job should do

The bundle must be published **before** a release that fetches it: the runtime URL
(`pin.bundle_url(model_download.REPO_SLUG)`) 404s until
`scripts/publish_llama_server_bundle.sh` has run. There is intentionally no
upstream fallback.

The Windows release job currently supplies nothing, so it warns and bundles no
server (see `docs/TODO.md`, the Windows-build entry). To ship one, the job should:

1. fetch `pin.UPSTREAM_URL`, verifying `pin.ASSET_SHA256`;
2. pass the archive as `VT_LLAMA_SERVER_ASSET` (a digest is then checked by
   default — `VT_LLAMA_SERVER_SHA256` only overrides it for a deliberate alternate);
3. leave `PATH` alone — the build must never resolve the server from it (CWE-427).

`build_offline.py` also reports the Microsoft VC++ runtime as a **prerequisite**:
the upstream archive does not contain `MSVCP140.dll`/`VCRUNTIME140*.dll`, so a
machine without the redistributable cannot start the server even with the whole
set copied.

## Verifying a release

```bash
gh release view v1.4.4
```

Expect exactly **five** assets:

| Asset | ~Size |
| :--- | :--- |
| `vt-x86_64.AppImage` | ~1.14 GB |
| `VoiceTranscriber-windows-x86_64.zip` | ~373 MiB |
| `VoiceTranscriber-windows-x86_64-setup.exe` | ~259 MiB |
| `REQUIREMENTS.txt` | ~4 KB |
| `SHA256SUMS.txt` | ~300 B |

plus GitHub's own `Source code (zip)` / `Source code (tar.gz)`, which every tag
gets automatically and CI does not build. Older shapes are legitimate history,
not drift: `v1.4.4` carried four assets (no `SHA256SUMS.txt`, which the
`checksums` job adds) and releases that predate `REQUIREMENTS.txt` had two and no
manifest; those have since been pruned (see below). A release with more than
five assets, or with weights attached, means something was hand-uploaded.

Verify the downloads before trusting them — this is what the checksum asset is
for:

```bash
nix develop --command gh release download v1.4.4 \
  -p SHA256SUMS.txt -p vt-x86_64.AppImage \
  -p VoiceTranscriber-windows-x86_64.zip \
  -p VoiceTranscriber-windows-x86_64-setup.exe
nix develop --command sha256sum -c SHA256SUMS.txt
```

`SHA256SUMS.txt` is written by `sha256sum` in the `checksums` job from the assets
the two build jobs just attached, so it always describes the upload that is live
(`<digest>  <name>` lines, readable by `sha256sum -c`). It covers the three
binaries and deliberately not `REQUIREMENTS.txt`: that file carries the digests
of the *bundles* it names, and is regenerable from the source tree, whereas a
binary's digest is the only way to tell a truncated or replaced download.
The Windows zip and the installer are the same PyInstaller bundle: the installer
is the primary download (one file, per-user install, Start Menu entry), the zip
is the portable fallback. The installer being **smaller** than the zip it wraps
is expected, not a truncated upload: Inno Setup uses solid LZMA2 where
`Compress-Archive` uses deflate — measured on v1.4.2, 259 MiB against 373 MiB.
That release is also the first with a log-verified installer build: the job
printed `App version: 1.4.2`, Inno Setup 6.7.1 compiled in 91 s, and the resulting
`272,089,917` bytes matched the uploaded asset exactly. Both asset names are unversioned on purpose, so
`releases/latest/download/<name>` is a stable link; the version lives inside the
installer (`/DAppVersion=`, read from `voice_transcriber.__version__`, never the
tag) and in the app itself.

`REQUIREMENTS.txt` is the manifest of what this build resolves at run time: one
block per registered model bundle (tag, base URL, `SHA256SUMS` name, revision,
per-file digests) and one for the pinned `llama-server`. It is **generated** by
`scripts/write_release_requirements.py`, which reads the values out of
`model_download.MODELS` and `llama_server_bundle` — the same declarations the
client uses — so it cannot drift and must never be hand-edited or hand-uploaded.
Regenerate locally with:

```bash
nix develop --command python scripts/write_release_requirements.py \
  --tag v1.4.2 --out REQUIREMENTS.txt
```

Every bundle it names has to be published **before** the release that names it,
which is why publishing a bundle precedes a release that fetches it ("Release
ordering" below).

`release.yml` builds the AppImage on `ubuntu-latest` and the Windows ZIP on
`windows-latest`, each with `fail_on_unmatched_files: true`, so a build that
produces nothing fails the job instead of publishing a release with no asset.
Only `x86_64` is built — `aarch64-linux` and macOS packaging are open (see
TODO.md); the asset names carry the architecture so a future arm build can attach
to the same release.

The Windows ZIP deliberately ships **no** `llama-server`: the pinned backend is
fetched on demand at runtime (see "The pinned llama-server bundle"), so its
absence is expected — and the build prints a `::warning::` saying exactly that,
which is not a failure.

An app release carrying weight assets means someone hand-uploaded them; they are
dead weight, because the client resolves weights from the shared
`PREREQUISITES` release (by revision-named manifest), never from a version tag.

Check the bundle, which is what first-run users actually download:

```bash
TAG=$(nix develop --command python -c 'import sys; sys.path.insert(0,"src");
from voice_transcriber import releases; print(releases.PREREQUISITES_TAG)')
nix develop --command gh release view "$TAG"
```

Expect every bundle's parts (each pair with its own manifest) plus the
llama-server archive and its manifest — and **not** `vt-x86_64.AppImage` or
`VoiceTranscriber-windows-x86_64.zip`: those belong to an app release.

End-to-end check that the *client* path works — i.e. what a first-run user gets.
This exercises the real download/verify/install code.

> **Warning: this pulls the full ~2.9 GB of weights.** Run it on a good
> connection — not on a metered or tethered link. It is not part of routine
> release verification.

```bash
# Force a clean install into a throwaway dir and confirm it round-trips.
# `src/` is not on PYTHONPATH in the dev shell, and `python -m model_download`
# would hit the re-export shim, which never runs this module's ``__main__`` (it
# exits 0 having done nothing) -- so name the package module explicitly.
VT_MODEL_DIR=$(mktemp -d)/cohere \
  nix develop --command env PYTHONPATH=src python -m voice_transcriber.model_download
```

It fetches the manifest, downloads both parts, checks each SHA-256, decompresses,
extracts, and re-hashes `model.safetensors` against the pinned
`SAFETENSORS_SHA256`, then writes `SOURCE.json` provenance. Any mismatch aborts
with no partial install. Point `VT_MODEL_RELEASE_BASE` at a specific tag to test
a tag other than the default.

---

## Where the weights live

In `src/voice_transcriber/releases.py` (a leaf module: see its docstring for why
the tag is not declared in either module that needs it):

```python
PREREQUISITES_TAG    = "PREREQUISITES"
PREREQUISITES_TITLE  = "Prerequisites (model weights and formatter backend)"
```

and in `src/voice_transcriber/model_download.py`, per spec:

```python
release_base = f"https://github.com/{REPO_SLUG}/releases/download/{releases.PREREQUISITES_TAG}"
```

`MODEL_BUNDLE_TAG` and `DEFAULT_RELEASE_BASE` survive as deprecated aliases of
the cohere entry, which is what the publisher reads.

The client never consults `/releases/latest`. That tag belongs to the AppImage,
and resolving weights through it is what previously let a mid-upload bundle
shadow a complete one. The bundle URL is instead **derived from the shared tag**:

- **A new app release uploads nothing.** Nothing in the URL changes between app
  versions, so publishing prerequisites stays a once-per-revision job.
- **Bumping `REVISION` adds assets** to the same release instead of renaming a
  tag, so nothing forces a publish — a revision that was never published shows
  up as a missing manifest (see "Why one shared tag, and what it costs").
- Weights can never silently come from the wrong revision: the manifest name
  embeds the revision (`cohere-transcribe-<rev>.SHA256SUMS`), so a release
  holding a *different* revision 404s on the manifest and is skipped.

Candidate order is `[requested base, DEFAULT_RELEASE_BASE]`, deduplicated — an
explicit override or `VT_MODEL_RELEASE_BASE` is tried first, with the canonical
bundle still appended as a fallback. Before committing to a candidate the client
**HEAD-checks every part named in the manifest**, because a manifest can name
parts that are absent (an aborted or hand-managed publish). That check means a
bundle that is mid-upload or was abandoned is skipped rather than breaking the
install; `scripts/publish_model_bundle.sh` also publishes in the correct order —
parts first, manifest last — and refuses to publish a manifest for missing
parts.

`LEGACY_RELEASE_BASE` (a hard-coded `v1.1.0` fallback) was removed once
`model-cohere-499888924f5f` was published.

History: `v1.1.1` shipped AppImage-only and served weights from the `v1.1.0`
tag. `v1.2.0` (cut just before the revision-keyed scheme) tried
`/releases/latest` and then fell back to `v1.1.0`. From the revision-keyed
bundle onward, no app release carries weights at all.

### Which releases are disposable, and which are not

**Never delete anything in the `PREREQUISITES` release.** Those assets *are* the
runtime download path for every shipped app: the client resolves
`.../releases/download/PREREQUISITES/<manifest>` at first run and on demand. It
is also a pre-release, so it never competes with an app download for
`/releases/latest`.

This rule used to name four separate bundle tags (`model-cohere-<rev12>`,
`model-formatter-<rev12>`, `model-diarization-<rev12>`,
`tool-llama-server-<pin>`); they hold the same role, consolidated into one release
on 2026-10-13 ("Why one shared tag, and what it costs").

**App releases are the disposable ones.** No current client resolves anything
through an app tag, so deleting an old `vX.Y.Z` release costs only the
bookmarked download URL and any third-party catalogue entry that pinned it.
Delete the release, not the git tag: `gh release delete <tag>` keeps the tag
unless you add `--cleanup-tag`, and the tag is what `CHANGELOG.md`'s compare
links need.

**Known drift (checked against the API 2026-10-12):** the `v1.1.0`, `v1.1.1` and
`v1.2.0` releases **no longer exist** — the API 404s them. Any surviving
`v1.1.1`/`v1.2.0` install therefore can no longer fetch weights, and has to be
pointed at `PREREQUISITES` or given the files via `VT_MODEL_DIR`.

**Pruned 2026-10-13 (the consolidating release):** the four per-revision bundle
releases — `model-cohere-499888924f5f`, `model-formatter-34add00a48a2`,
`model-diarization-24615ee884c8`, `tool-llama-server-b11429` — were deleted once
`v1.4.4`, the first app version that reads `PREREQUISITES`, had shipped. Their 11
assets were verified byte-identical to the copies in `PREREQUISITES` before the
deletion. Consequences, deliberately accepted: **app versions older than v1.4.4
can no longer fetch prerequisites** (installed weights keep working; a fresh
install of an older version, or its on-demand formatter backend, cannot
download), and the only other copies of that payload are under `dist/` on the
build host. Git tags were kept.

**Pruned 2026-10-12:** `v1.2.1`, `v1.3.0` and `v1.3.1` were deleted under that
rule — release objects and assets removed, git tags kept, so `CHANGELOG.md`'s
compare links still resolve. Nothing a shipped client fetches was deleted. Their
assets were (all `vt-x86_64.AppImage` + `VoiceTranscriber-windows-x86_64.zip`):
`v1.2.1` sha256 `d31080ed…`/`2c75f331…`, `v1.3.0` `01c8ef85…`/`4d2c2193…`,
`v1.3.1` `7d890099…`/`a8413b74…`. Re-uploading a deleted asset is not possible
from here: the old bundles are gone from the build host too, so re-building the
same tag is the only way back.

**Pruned 2026-10-13, first pass:** `v1.4.0` followed the earlier prune under the
same rule (release object and assets removed, tag kept). Its assets were
`vt-x86_64.AppImage` sha256 `112eac3d…` and `VoiceTranscriber-windows-x86_64.zip`
`172999b3…`, both undownloaded.

**Pruned 2026-10-13, second pass:** `v1.4.1`, `v1.4.2` and `v1.4.3`, leaving
`v1.4.4` as the only app download and `PREREQUISITES` as the only other release
(tags kept again). Their assets, all `vt-x86_64.AppImage` +
`VoiceTranscriber-windows-x86_64.zip`, with the later two also carrying a
`REQUIREMENTS.txt` and a `-setup.exe`: `v1.4.1` `638e15ef…`/`213b73b3…`,
`v1.4.2` `385e3ace…`/`fac56bd8…`, `v1.4.3` `aa9ae602…`/`19b736cb…`. This is the
trade above taken to its end: **there is no previous version to roll back to**.
It was cheap by then because those versions cannot fetch prerequisites anyway
(see the consolidation note), so installing one was already degraded.

---

## Client-side install behaviour

Worth knowing when debugging "it can't find the model":

Install target order (`cohere_models_dir()`):

1. `$VT_MODEL_DIR` if set,
2. a frozen (PyInstaller) `_MEIPASS` bundle,
3. `<repo>/.git`'s `models/cohere` when running from a **writable** checkout,
4. otherwise the per-user data dir — `~/.local/share/vt/models/cohere` on
   Linux/macOS, `%LOCALAPPDATA%\vt\models\cohere` on Windows (or
   `$XDG_DATA_HOME/vt`).

Steps 3–4 matter because the Nix store and AppImage installs are read-only, so
they must use the per-user dir. A `SOURCE.json` recording repo, revision,
release tag, sha256, license, and install date is written next to the weights.

Environment knobs:

| Variable | Effect |
| :--- | :--- |
| `VT_MODEL_DIR` | Explicit install dir; overrides all other targets |
| `VT_AUTO_DOWNLOAD_MODEL` | `0`/`false`/`no`/`off` disables auto-download |
| `VT_MODEL_RELEASE_BASE` | Override the asset base URL (default: the shared `PREREQUISITES` release assets) |
| `XDG_DATA_HOME` | Relocates the per-user fallback (useful in tests) |

Manual check of an existing install:

```bash
nix develop --command env PYTHONPATH=src \
  python -m voice_transcriber.model_download --verify-only
```

---

## Gotchas

- **Nix flakes only see git-tracked files.** A new file under `src/` left
  untracked is excluded from `nix build` / `nix run`, shipping a build whose
  `main.py` imports a module that is not there. `git add` before building.
- **`result/` is stale until rebuilt** — it symlinks to the last `nix build`.
- **The release object does not exist until CI creates it.** `gh release upload`
  against a tag with no Release object fails; wait for the workflow. (If you
  genuinely need to get ahead of it, `gh release create v1.2.0 --verify-tag
  --notes "..."` first — CI's `softprops` step will then attach the AppImage to
  the existing release rather than creating a second one.)
- **`config/config.yaml` is a real user config** (untracked). Manual commands
  must not clobber it; restore anything you change.
- **Don't `pkill -f "src/main.py"`** — the pattern matches the shell running the
  command too. Use `ps -ef | grep -F main.py` and kill by PID.
