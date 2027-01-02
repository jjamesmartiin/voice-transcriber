"""
First-run model acquisition from GitHub Releases — no Hugging Face required.

A single :class:`ModelSpec` registry (see :data:`MODELS`) declares every
redistributable model: its upstream repo/revision, the release-asset prefix, the
SHA-256 of each redistributed file, its license and its install directory.
CohereLabs/cohere-transcribe-03-2026 is the first entry; a GGUF formatter and
ONNX diarization graphs are declared here the same way. When the app needs a
model and no local copy exists, this module downloads the parts, verifies their
SHA-256, decompresses/concatenates them, and installs them so the backend can
load fully offline afterwards (local_files_only=True). Verification is driven by
the spec's ``digests`` map and never assumes a particular filename.

Install location (see :func:`models_dir`): when the app runs from a git checkout
of this repository, the weights unpack into ``<repo>/models/<target_subdir>`` so
it is obvious they belong to / came from this project; read-only installs (Nix
store, AppImage) fall back to ``~/.local/share/vt/models/<target_subdir>``. A
SOURCE.json provenance file is written next to the weights recording the origin
repo, release tag, sha256, license, and install date.

Pure stdlib: urllib for download, lzma for decompression, tarfile for extract.

Env knobs:
  VT_MODEL_DIR            explicit Cohere ASR model install directory. Optional
                          bundles only reuse it when they are already complete
                          there, so a Cohere directory can never be rewritten by
                          an optional-model install.
  VT_AUTO_DOWNLOAD_MODEL  "0"/"false" disables automatic download
  VT_MODEL_RELEASE_BASE   base URL of the release assets (default: the
                          shared PREREQUISITES release in
                          jjamesmartiin/voice-transcriber)
  XDG_DATA_HOME           (standard) relocates the per-user fallback for testing
"""
import dataclasses
import hashlib
import http.client
import logging
import lzma
import os
import re
import shutil
import socket
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request

logger = logging.getLogger(__name__)

_last_install_errors: dict = {}
_last_install_errors_lock = threading.Lock()


def _record_install_error(name, message):
    """Keep the last failure reason for a background-install callback."""
    text = str(message).strip() or "install failed"
    with _last_install_errors_lock:
        _last_install_errors[name] = text
    logger.warning("%s model install failed: %s", name, text)
    return text


def _clear_install_error(name):
    with _last_install_errors_lock:
        _last_install_errors.pop(name, None)


def _install_error(name):
    with _last_install_errors_lock:
        return _last_install_errors.get(name)


try:
    from voice_transcriber import releases
except ImportError:  # run as a script: `python src/voice_transcriber/model_download.py`
    import releases

# Path resolution lives in its own network-free module so a module that only
# needs a path does not import this downloader and, with it, an HTTP client.
# Re-exported here (including the private helpers ``_has_repo_marker`` and
# ``_per_user_model_dir``) so existing callers and tests that ask this module
# for a path keep working unchanged.
try:
    from voice_transcriber.paths import (
        find_repo_root,
        get_data_dir,
        _has_repo_marker,
        _per_user_model_dir,
    )
except ImportError:  # run as a script: `python src/voice_transcriber/model_download.py`
    from paths import (  # noqa: F401
        find_repo_root,
        get_data_dir,
        _has_repo_marker,
        _per_user_model_dir,
    )


@dataclasses.dataclass(frozen=True)
class ModelSpec:
    """Everything the installer and the publisher need to know about one model.

    This registry is the single declaration home for every model constant: a
    repo id, revision, digest, bundle tag, license or target directory is
    written down here and nowhere else. ``tests/shared/test_model_download.py``
    pins that no other module duplicates those values.

    Verification is deliberately format-agnostic: ``digests`` maps *each*
    redistributed file to its SHA-256, so a ``model.safetensors`` HF snapshot, a
    single ``.gguf`` formatter and a set of ``.onnx`` diarization graphs all flow
    through the same installer without a special case. Adding a model is adding
    an entry to :data:`MODELS`; the packager and publisher read the entry.
    """

    name: str                        # registry key, e.g. "cohere"
    display_name: str                # human label used in console messages
    description: str                 # one provenance line, used in NOTICE
    repo_id: str                     # source Hugging Face repo id
    revision: str                    # pinned upstream revision
    asset_prefix: str                # release prefix: "<prefix>.partN.xz"
    bundle_tag: str                  # GitHub release tag hosting the assets
    release_base: str                # base URL the installer downloads from
    package_files: tuple = ()        # files the packager stages into the tar
    required_local: tuple = ()       # minimal set meaning "loadable locally"
    digests: dict = dataclasses.field(default_factory=dict)  # file -> sha256
    #: Other known-good copies of a file in ``digests``, accepted by the
    #: installer and the load check alike (file -> tuple of sha256). The
    #: publisher stays strict: a bundle must match ``digests``.
    also_trusted: dict = dataclasses.field(default_factory=dict)
    #: Config-layer model ids that select this entry. ``formatter_model: s1-mini``
    #: and ``diarization_model: diarization`` are user-facing values; this maps
    #: them back to the registry key so the mapping lives in exactly one place.
    model_ids: tuple = ()
    license_file: str = ""           # repo-relative license to ship
    #: Repo-relative NOTICE to ship *verbatim*. Empty means "generate one from
    #: the spec" (the Cohere behaviour). A model whose upstream NOTICE carries
    #: an operative clause - S1-mini's naming term - must ship that exact text.
    notice_file: str = ""
    license_name: str = ""           # short license label (NOTICE, provenance)
    target_subdir: str = ""          # <models root>/<target_subdir>
    download_hint: str = ""          # size hint shown in the download prompt
    # Formal names for the legal NOTICE artifact only. These are deliberately
    # separate from ``display_name``/``license_name``: console messages want a
    # short label ("Cohere Transcribe"), whereas a NOTICE is a legal artifact
    # and must keep the exact wording it has always shipped with. Empty means
    # "fall back to the short label".
    notice_title: str = ""           # formal model name on the NOTICE
    license_title: str = ""          # formal license name on the NOTICE


# Single source of truth for the publishing target: scripts/publish_model_bundle.sh
# reads these back out of the registry so it cannot drift from the client.
REPO_SLUG = "jjamesmartiin/voice-transcriber"
_REPO_URL = f"https://github.com/{REPO_SLUG}"

# Every prerequisite lives in one release tag; the tag itself lives in
# :mod:`voice_transcriber.releases` because this module imports the network
# stack and the formatter's pin module must not.
#
# Weights are addressed by *model revision*, never by app release: the revision
# is compiled into the binary and already names the asset files, so every app
# version resolves to the same bundle and publishing weights is a
# once-per-revision job, not a once-per-version one.
_COHERE_REVISION = "499888924f5f1313b48ab0686c8f3a94178a4709"
_COHERE_SHA256 = "987bd3e141c7bfdb5a78f5db11397ee7737308357e6cc0a3f36a4979b158137a"
_COHERE_CONFIGURATION_SHA256 = (
    "2a33be079910efb6ea3c40d5d34cda69a8ffbbc76da93b218338fb71d30f9fef"
)
_COHERE_MODELING_SHA256 = (
    "ca5a0b67a1cba76e86e54a3bfe350255a17868f27a4b2faa400c2daa520193e0"
)
_COHERE_PROCESSING_SHA256 = (
    "151f965b721c068897cbf199296aa3d4d652dffaa2387d6edef7f10a9b16fb74"
)
# The published bundle carries this copy. The second one is installed on some
# machines and differs only by an added ``convert_ids_to_tokens``.
_COHERE_TOKENIZATION_SHA256 = (
    "6b3df3814b6604d0ba9f35e1d058b128937c7d404f6b9dc275d574e013f010b2"
)
_COHERE_TOKENIZATION_FAST_SHA256 = (
    "415fff67e1226d3467c71d22144e56825fd42c8ee41f677bdabe3a86119141ec"
)
# The JSON files that *choose* code, not just weights: `config.json` carries the
# `auto_map` that names the remote module, and the processor configs carry the
# same for `AutoProcessor`. Pinning the four `.py` files without these left the
# pointer to them unpinned, so a rewritten `config.json` could name any module.
_COHERE_CONFIG_JSON_SHA256 = (
    "5de7e586cec6d8f51225c8d5fe17a56a3043dda9af8c42f9cb01dd545905eb18"
)
_COHERE_PROCESSOR_CONFIG_SHA256 = (
    "d5eff85971bab7f42480856f8fb397d8dd966858d67049def99aa8a665aa87d5"
)
_COHERE_PREPROCESSOR_CONFIG_SHA256 = (
    "9f297d330646ecc8ebb9dc5784f48b7c35b118c913e306a1ccd0192f2c976332"
)
_COHERE_GENERATION_CONFIG_SHA256 = (
    "a4837377b5696b1d04033536f25a6d0a11d5e613c6d7d75bf20ffc463ae642c6"
)
_COHERE_TOKENIZER_CONFIG_SHA256 = (
    "b462e16e04c9dbae82289b6ef9b080d8dbad331586ece3ebded0bd09996db636"
)
_COHERE_TOKENIZER_JSON_SHA256 = (
    "780ccca2de2ccd289971b1fb7d4f0b5ec2dc908872f6e350181c7eba9db3fa9f"
)
_COHERE_TOKENIZER_MODEL_SHA256 = (
    "6d21e6a83b2d0d3e1241a7817e4bef8eb63bcb7cfe4a2675af9a35ff3bbf0e14"
)
_COHERE_SPECIAL_TOKENS_MAP_SHA256 = (
    "1814ce01458ff6a72b04a6618e75f18ce627be4dc17619cd3a7cd7f71e137f0f"
)
_COHERE_TAG = releases.PREREQUISITES_TAG

COHERE = ModelSpec(
    name="cohere",
    display_name="Cohere Transcribe",
    description="Automatic Speech Recognition model by Cohere / Cohere Labs.",
    repo_id="CohereLabs/cohere-transcribe-03-2026",
    revision=_COHERE_REVISION,
    asset_prefix=f"cohere-transcribe-{_COHERE_REVISION}",
    bundle_tag=_COHERE_TAG,
    release_base=f"{_REPO_URL}/releases/download/{_COHERE_TAG}",
    package_files=(
        "config.json",
        "generation_config.json",
        "model.safetensors",
        "modeling_cohere_asr.py",
        "configuration_cohere_asr.py",
        "processing_cohere_asr.py",
        "tokenization_cohere_asr.py",
        "processor_config.json",
        "preprocessor_config.json",
        "tokenizer_config.json",
        "tokenizer.json",
        "tokenizer.model",
        "special_tokens_map.json",
    ),
    required_local=(
        "config.json", "model.safetensors", "tokenizer.json",
        "modeling_cohere_asr.py", "processor_config.json",
    ),
    digests={
        "model.safetensors": _COHERE_SHA256,
        "config.json": _COHERE_CONFIG_JSON_SHA256,
        "processor_config.json": _COHERE_PROCESSOR_CONFIG_SHA256,
        "preprocessor_config.json": _COHERE_PREPROCESSOR_CONFIG_SHA256,
        "configuration_cohere_asr.py": _COHERE_CONFIGURATION_SHA256,
        "modeling_cohere_asr.py": _COHERE_MODELING_SHA256,
        "processing_cohere_asr.py": _COHERE_PROCESSING_SHA256,
        "tokenization_cohere_asr.py": _COHERE_TOKENIZATION_SHA256,
        "generation_config.json": _COHERE_GENERATION_CONFIG_SHA256,
        "tokenizer_config.json": _COHERE_TOKENIZER_CONFIG_SHA256,
        "tokenizer.json": _COHERE_TOKENIZER_JSON_SHA256,
        "tokenizer.model": _COHERE_TOKENIZER_MODEL_SHA256,
        "special_tokens_map.json": _COHERE_SPECIAL_TOKENS_MAP_SHA256,
    },
    also_trusted={
        "tokenization_cohere_asr.py": (_COHERE_TOKENIZATION_FAST_SHA256,),
    },
    license_file="config/licenses/Cohere-Apache-2.0.txt",
    license_name="Apache-2.0",
    # Pinned so the published NOTICE stays byte-identical to every release so
    # far: "2B" is part of the formal name, and a NOTICE cites the license by
    # its full title rather than the SPDX id used in console/provenance text.
    notice_title="Cohere Transcribe 2B",
    license_title="the Apache License, Version 2.0",
    target_subdir="cohere",
    download_hint="~2.8 GB (~3.9 GB uncompressed on disk)",
)

#: The registry. Every redistributable artifact is one entry here; the packager
#: and publisher read the entry, and the installers resolve through it. Adding a
#: model is adding an entry, never a branch in the installer.

# --- Formatter: S1-mini (GGUF, llama.cpp) ----------------------------------
# The quant lives in a *separate* repo from the base model: superwhisper/s1-mini
# ships no GGUF at all. Pin by commit sha, because the repo has no tags (a
# ``v1`` ref 404s). The digest is the extracted file, not the download wrapper.
_FORMATTER_REVISION = "34add00a48a2e5d24e5a4ee5405a99620a3a240c"
_FORMATTER_SHA256 = "3b41ebe2502cbd03e811d5d16b022f5ab551eda58d62597d152f89535003c634"
_FORMATTER_TAG = releases.PREREQUISITES_TAG

FORMATTER = ModelSpec(
    name="formatter",
    # The licence's additional term requires exactly this attribution wherever
    # the model is named, so it is the display name as well as the NOTICE title.
    display_name='"S1-mini" by "Superwhisper"',
    description="On-device transcript formatter by Superwhisper.",
    repo_id="superwhisper/s1-mini-GGUF",
    revision=_FORMATTER_REVISION,
    asset_prefix=f"s1-mini-{_FORMATTER_REVISION}",
    bundle_tag=_FORMATTER_TAG,
    release_base=f"{_REPO_URL}/releases/download/{_FORMATTER_TAG}",
    package_files=("s1-mini-q4_k_m.gguf",),
    required_local=("s1-mini-q4_k_m.gguf",),
    digests={"s1-mini-q4_k_m.gguf": _FORMATTER_SHA256},
    model_ids=("s1-mini",),
    license_file="config/licenses/S1-mini-Apache-2.0.txt",
    notice_file="config/licenses/S1-mini-NOTICE.txt",
    license_name="Apache-2.0 (with an additional naming term)",
    notice_title="S1-mini",
    license_title=("the Apache License, Version 2.0, plus the additional "
                   "naming term"),
    target_subdir="formatter",
    download_hint="~462 MiB",
)

# --- Diarization: pyannote segmentation + 3D-Speaker embedding --------------
# Both graphs come from k2-fsa/sherpa-onnx GitHub releases; the embedding asset
# bucket really is misspelled ``recongition`` upstream, so the URLs are copied
# literally. The revision is the segmentation tarball's sha256: it is the
# primary artifact and pins the bundle tag to the content, the same way the
# Cohere and formatter tags pin to a commit sha.
_DIARIZATION_TARBALL_SHA256 = (
    "24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488"
)
#: Extracted pyannote segmentation graph (what we redistribute).
_DIARIZATION_SEGMENTATION_SHA256 = (
    "220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079"
)
#: 3D-Speaker eres2net embedding graph (VoxCeleb English-trained).
_DIARIZATION_EMBEDDING_SHA256 = (
    "c59158379255ad66e161679cca6af8d52d51e389e3224ab7d7a7baae295c2db5"
)
_DIARIZATION_REVISION = _DIARIZATION_TARBALL_SHA256
_DIARIZATION_TAG = releases.PREREQUISITES_TAG
#: Installed layout the backend reads (see diarizers/sherpa_onnx.py).
_DIARIZATION_SEGMENTATION_PATH = (
    "sherpa-onnx-pyannote-segmentation-3-0/model.onnx"
)
_DIARIZATION_EMBEDDING_PATH = (
    "3dspeaker_speech_eres2net_sv_en_voxceleb_16k.onnx"
)

DIARIZATION = ModelSpec(
    name="diarization",
    display_name="Diarization (sherpa-onnx)",
    description="Speaker diarization graphs: pyannote segmentation 3.0 "
                "(MIT) and a 3D-Speaker eres2net embedding (Apache-2.0).",
    repo_id="k2-fsa/sherpa-onnx",
    revision=_DIARIZATION_REVISION,
    asset_prefix=f"diarization-{_DIARIZATION_REVISION}",
    bundle_tag=_DIARIZATION_TAG,
    release_base=f"{_REPO_URL}/releases/download/{_DIARIZATION_TAG}",
    package_files=(
        _DIARIZATION_EMBEDDING_PATH,
        _DIARIZATION_SEGMENTATION_PATH,
    ),
    required_local=(
        _DIARIZATION_EMBEDDING_PATH,
        _DIARIZATION_SEGMENTATION_PATH,
    ),
    digests={
        _DIARIZATION_EMBEDDING_PATH: _DIARIZATION_EMBEDDING_SHA256,
        _DIARIZATION_SEGMENTATION_PATH: _DIARIZATION_SEGMENTATION_SHA256,
    },
    model_ids=("diarization",),
    license_file="config/licenses/Diarization-LICENSES.txt",
    notice_file="config/licenses/Diarization-NOTICE.txt",
    license_name="MIT (segmentation) and Apache-2.0 (embedding)",
    notice_title="sherpa-onnx diarization models",
    license_title="MIT (segmentation) and Apache-2.0 (embedding)",
    target_subdir="diarization",
    download_hint="~40 MB",
)

MODELS: dict = {
    COHERE.name: COHERE,
    FORMATTER.name: FORMATTER,
    DIARIZATION.name: DIARIZATION,
}

# --- Backward-compatible constant aliases (deprecated) ---------------------
# Kept so existing callers, docs and the publisher's constant import keep
# working unchanged. New code should read a ModelSpec out of MODELS instead.
REPO_ID = COHERE.repo_id
REVISION = COHERE.revision
SAFETENSORS_SHA256 = COHERE.digests["model.safetensors"]
MODEL_BUNDLE_TAG = COHERE.bundle_tag
DEFAULT_RELEASE_BASE = COHERE.release_base
_REQUIRED_LOCAL = list(COHERE.required_local)


def get_spec(name):
    """Return the :class:`ModelSpec` registered under ``name``.

    Raises ``KeyError`` (never a silent ``None``) for an unknown model so a typo
    fails at the call site instead of installing nothing.
    """
    try:
        return MODELS[name]
    except KeyError:
        known = ", ".join(sorted(MODELS))
        raise KeyError(f"unknown model {name!r} (known: {known})") from None


def registry_name_for_model(model_id):
    """Registry key whose ``model_ids`` contains ``model_id``, or ``None``.

    A config value (``formatter_model: s1-mini``, ``diarization_model:
    diarization``) is a *model id*, not a registry key. This is the one place
    that mapping lives, so the settings layer and the loaders cannot drift.
    """
    key = str(model_id or "").strip().lower()
    if not key:
        return None
    for name, spec in MODELS.items():
        if key in tuple(getattr(spec, "model_ids", ()) or ()):
            return name
    return None


def _resolved_spec(name, revision=None):
    """Return the spec for ``name``, allowing a legacy revision override.

    The override recomputes the revision-derived constants and exists only for
    the deprecated ``*_cohere`` aliases and the tests written against them; a
    real registry entry always pins its own revision.
    """
    spec = get_spec(name)
    if not revision or revision == spec.revision:
        return spec
    template = spec.asset_prefix.replace(spec.revision, "{revision}")
    return dataclasses.replace(
        spec,
        revision=revision,
        asset_prefix=template.format(revision=revision),
        # The tag is shared now, so an alternate revision adds assets to it rather
        # than getting a tag of its own; the asset names carry the revision.
        bundle_tag=releases.PREREQUISITES_TAG,
        release_base=f"{_REPO_URL}/releases/download/{releases.PREREQUISITES_TAG}",
    )

_status_handler = None  # set by the app: fn(stage: str, pct: int, text: str)

#: Whether ``input()`` may be used for a consent prompt. ``None`` means "decide
#: from ``sys.stdin.isatty()``" (standalone use). The app sets it to ``False``
#: because a full-screen TUI (Rich or ratatui) owns the terminal in raw mode and
#: consumes keystrokes: a prompt written there is invisible and blocks forever.
_prompt_allowed = None


def set_prompt_allowed(allowed):
    """Tell the installer whether stdin is safe to prompt on.

    ``None`` restores the tty heuristic; ``False`` is what the app passes once a
    TUI owns the terminal. Prompting is a *courtesy* for standalone use
    (``python -m voice_transcriber.model_download``); under a TUI consent has to
    come through the status handler and an explicit command instead.
    """
    global _prompt_allowed
    _prompt_allowed = None if allowed is None else bool(allowed)


def _can_prompt() -> bool:
    """Whether a yes/no prompt on stdin can be shown right now."""
    if _prompt_allowed is not None:
        return _prompt_allowed
    try:
        return bool(sys.stdin and sys.stdin.isatty())
    except Exception:
        return False


def _auto_download_enabled() -> bool:
    """True when ``VT_AUTO_DOWNLOAD_MODEL`` already carries the user's consent."""
    return os.environ.get("VT_AUTO_DOWNLOAD_MODEL", "").strip().lower() in (
        "1", "true", "yes", "always")


def set_status_handler(fn):
    """Register a UI callback for download progress (optional)."""
    global _status_handler
    _status_handler = fn


#: Stage of the one-off "not installed, run the download verb" notice. UIs must
#: show it even while busy: it is raised from the transcription thread.
CONSENT_STAGE = "Download needed"


def _notify(stage, pct, text):
    if _status_handler:
        try:
            _status_handler(stage, int(pct), text)
        except Exception:
            pass
        return
    print(text, flush=True)


def models_dir(name):
    """Preferred writable install target for the model registered as ``name``.

    Order: $VT_MODEL_DIR override -> <repo checkout>/models/<target_subdir> (so
    the weights live visibly inside the project they came from) -> per-user data
    dir (~/.local/share/vt/models/<target_subdir>) for read-only installs
    (Nix/AppImage).
    """
    return _models_dir_for(get_spec(name))


def _models_dir_for(spec):
    """Implementation of :func:`models_dir` for a resolved spec."""
    override = os.environ.get("VT_MODEL_DIR", "").strip()
    # VT_MODEL_DIR is the documented Cohere override (`run.bat --model-dir`).
    # Returning it for every spec made an optional-model install treat the
    # Cohere folder as an incomplete formatter/diarization directory, and the
    # installer would remove and replace it. Optional models may reuse an
    # explicit directory only when they are already complete there.
    if override and (spec.name == "cohere"
                     or is_model_complete(spec.name, os.path.abspath(override))):
        return os.path.abspath(override)
    if override:
        logger.debug(
            "VT_MODEL_DIR=%s is not a complete %s install; using the normal target",
            override, spec.name,
        )
    subdir = spec.target_subdir
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(sys.executable)
        for cand in [
            os.path.join(exe_dir, "models", subdir),
            os.path.join(exe_dir, "model", subdir),
            os.path.join(exe_dir, "models"),
            exe_dir,
        ]:
            if os.path.isdir(cand) and is_model_complete(spec.name, cand):
                return cand
        if hasattr(sys, "_MEIPASS"):
            for cand in [
                os.path.join(sys._MEIPASS, "models", subdir),
                os.path.join(sys._MEIPASS, "models"),
                sys._MEIPASS,
            ]:
                if os.path.isdir(cand) and is_model_complete(spec.name, cand):
                    return cand
    root = find_repo_root()
    repo_dir = os.path.join(root, "models", subdir) if root else None
    per_user = _per_user_model_dir(subdir)

    # An existing, complete install always wins, wherever it lives. This keeps a
    # model that was installed into the per-user directory (when the checkout
    # was read-only, or before its registry entry existed) findable once the
    # checkout path becomes writable - registering a model must never make an
    # already-installed one unfindable.
    if repo_dir and is_model_complete(spec.name, repo_dir):
        return repo_dir
    if is_model_complete(spec.name, per_user):
        return per_user

    # Nothing installed yet: a writable checkout is the conventional target, so
    # the weights live visibly in the project they came from; read-only installs
    # (Nix store, AppImage) fall back to the per-user data dir.
    if repo_dir and (
        (os.path.isdir(repo_dir) and os.access(repo_dir, os.W_OK))
        or (not os.path.isdir(repo_dir) and os.access(root, os.W_OK))
    ):
        return repo_dir
    return per_user


def cohere_models_dir():
    """Deprecated alias for ``models_dir("cohere")``."""
    return models_dir("cohere")


def _write_provenance(spec, dest, base_url, resolved_url=None, source_kind="remote",
                      installed_digests=None):
    """Write SOURCE.json next to the weights so their origin is unambiguous."""
    import datetime as _dt
    # Which release this came from. ``resolved_url`` is where the request ended
    # up; a release asset redirects to objects.githubusercontent.com, whose URL
    # carries no tag, so fall back to the URL we asked for. Without that the
    # field is null for every real download while `download_url_base` still names
    # the tag -- exactly the ambiguity this file exists to remove.
    release_tag = None
    for url in (resolved_url, base_url):
        m = re.search(r"/releases/download/([^/]+)", url or "")
        if m:
            release_tag = m.group(1)
            break
    info = {
        "model": spec.repo_id,
        "revision": spec.revision,
    }
    # Keep the Cohere-era key for a safetensors snapshot; a format-agnostic spec
    # (GGUF / ONNX) records its whole digest map instead.
    digests = {**spec.digests, **(installed_digests or {})}
    if "model.safetensors" in digests:
        info["model_safetensors_sha256"] = digests["model.safetensors"]
    if set(digests) != {"model.safetensors"}:
        info["digests"] = digests
    info.update({
        "download_url_base": base_url,
        "release_tag": release_tag,
        "source_kind": source_kind,
        "license": spec.license_name + " (see LICENSE and NOTICE in this directory)",
        "installed_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "note": "Weights mirrored from the " + spec.repo_id + " HF snapshot via the "
                "voice-transcriber GitHub release, so the app runs without a "
                "Hugging Face account.",
    })
    try:
        with open(os.path.join(dest, "SOURCE.json"), "w") as f:
            import json as _json
            _json.dump(info, f, indent=2)
            f.write("\n")
    except Exception as e:
        print(f"(could not write SOURCE.json provenance: {e})")


def _release_base(spec):
    base = os.environ.get("VT_MODEL_RELEASE_BASE", spec.release_base).rstrip("/")
    if not base.startswith("https://"):
        raise ValueError(f"Model release base must use https://, got {base!r}")
    return base


def _release_candidates(primary, canonical=None):
    """Base URLs to try, most-preferred first, without duplicates.

    `primary` is whatever the caller asked for (an explicit base_url, the
    VT_MODEL_RELEASE_BASE override, or the spec's shared PREREQUISITES URL) and
    `canonical` is the spec's own bundle URL. The canonical bundle is appended as
    a fallback so an explicit or relocated base degrades to the real one instead
    of failing.
    """
    fallback = DEFAULT_RELEASE_BASE if canonical is None else canonical
    out = []
    for cand in (primary, fallback):
        c = (cand or "").rstrip("/")
        if c:
            if not c.startswith("https://"):
                raise ValueError(f"Model release base must use https://, got {c!r}")
            if c not in out:
                out.append(c)
    return out


_ORIGINAL_URLOPEN = urllib.request.urlopen
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _urlopen(req, timeout=120):
    """Open a URL without environment proxies, respecting test monkeypatching."""
    if urllib.request.urlopen is not _ORIGINAL_URLOPEN:
        return urllib.request.urlopen(req, timeout=timeout)
    return _OPENER.open(req, timeout=timeout)


def _asset_exists(url):
    """HEAD `url` to confirm a release asset is really there.

    The manifest is published before the parts it lists, so presence of
    SHA256SUMS says nothing about presence of the weights. Uses HEAD so the
    check costs two tiny requests rather than two gigabytes.
    """
    req = urllib.request.Request(
        url, method="HEAD", headers={"User-Agent": "vt-model-installer/1.0"})
    for attempt in (1, 2):
        try:
            with _urlopen(req, timeout=30) as resp:
                return 200 <= getattr(resp, "status", 200) < 300
        except urllib.error.HTTPError as e:
            # Some CDNs refuse HEAD outright; only a definite 404/410 means "absent".
            if e.code in (403, 405, 501):
                return True
            if e.code in (404, 410):
                return False
            last = e
        except (urllib.error.URLError, OSError, socket.timeout) as e:
            last = e
        if attempt == 1:
            time.sleep(1)
    print(f"Could not HEAD {url} ({last}); treating the asset as absent.", flush=True)
    return False


def _recorded_revision(directory):
    """The revision recorded in ``directory``'s ``SOURCE.json``, else ``None``.

    ``None`` means "unknown" (no file, unreadable, or no revision field) and is
    treated as "do not block" -- a hand-installed weights directory never has a
    SOURCE.json, and forcing a multi-gigabyte re-download over a JSON typo is
    worse than trusting the file list.
    """
    try:
        import json as _json
        with open(os.path.join(directory, "SOURCE.json"), "r", encoding="utf-8") as f:
            recorded = _json.load(f)
    except (OSError, ValueError):
        return None
    if isinstance(recorded, dict):
        revision = recorded.get("revision")
        if isinstance(revision, str) and revision.strip():
            return revision.strip()
    return None


def is_model_complete(name, directory=None):
    """True when a loadable local copy of ``name`` already exists (offline-ready).

    A revision recorded in ``SOURCE.json`` that differs from the spec's counts as
    incomplete: the weights are keyed by revision, so without this check a
    revision bump would leave every existing user silently running the previous
    model forever.
    """
    spec = get_spec(name)
    directory = directory or models_dir(name)
    if not all(os.path.exists(os.path.join(directory, f))
               for f in spec.required_local):
        return False
    return _recorded_revision(directory) in (None, spec.revision)


def verify_model_digests(name, directory=None):
    """Hash every required file and return a list of problems (empty == valid)."""
    spec = get_spec(name)
    directory = directory or models_dir(name)
    problems = []
    if not os.path.isdir(directory):
        return [f"directory does not exist: {directory}"]
    for fname in spec.required_local:
        path = os.path.join(directory, fname)
        if not os.path.isfile(path):
            problems.append(f"missing {fname}")
            continue
        expected = spec.digests.get(fname)
        if not expected:
            continue
        try:
            got = _sha256_file(path)
        except OSError as exc:
            problems.append(f"cannot read {fname}: {exc}")
            continue
        if got not in accepted_digests(spec, fname):
            problems.append(
                f"{fname} sha256 mismatch (expected {expected[:12]}…, got {got[:12]}…)"
            )
    return problems


#: The Cohere files that are code, or name the code to import. It loads with
#: ``trust_remote_code``, so these run as the user.
_COHERE_CODE_FILES = (
    "config.json", "processor_config.json", "preprocessor_config.json",
    "tokenizer_config.json", "generation_config.json",
    "configuration_cohere_asr.py",
    "modeling_cohere_asr.py", "processing_cohere_asr.py",
    "tokenization_cohere_asr.py",
)
def accepted_digests(spec, fname):
    """Every SHA-256 accepted for ``fname``; empty when the spec does not pin it."""
    if fname not in spec.digests:
        return ()
    return (spec.digests[fname], *spec.also_trusted.get(fname, ()))


def untrusted_code_files(directory):
    """Names of code-bearing model files that match no known-good hash."""
    spec = get_spec("cohere")
    changed = []
    for fname in _COHERE_CODE_FILES:
        path = os.path.join(directory, fname)
        # Missing counts too: transformers then takes the code to import from
        # another JSON file, which could name anything.
        if not os.path.isfile(path) or _sha256_file(path) not in accepted_digests(spec, fname):
            changed.append(fname)
    # transformers can also import custom_generate/generate.py, and Windows and
    # macOS find it however it is capitalised. Other subfolders are not imported
    # (a model kept beside the Windows .exe has the app's own files under it).
    for entry in sorted(os.listdir(directory)):
        if entry.lower() == "custom_generate":
            changed.append(f"{entry}/")
        elif entry.lower() == "adapter_config.json":
            # With peft installed, this points the load at another folder.
            changed.append(entry)
        elif entry.lower().endswith(".py") and entry not in _COHERE_CODE_FILES:
            changed.append(entry)
        elif (entry.lower().endswith(".json") and entry not in _COHERE_CODE_FILES
                and entry not in spec.digests and _names_code(
                    os.path.join(directory, entry))):
            changed.append(entry)
    return changed


def _names_code(path):
    """True when a JSON file tells transformers which code to import."""
    import json
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return '"auto_map"' in json.dumps(json.load(handle))
    except (OSError, ValueError):
        return False


def code_refusal(directory):
    """Why the Cohere model in *directory* must not be loaded, or ``None``."""
    if os.environ.get("VT_ALLOW_UNVERIFIED_MODEL", "").strip() == "1":
        return None
    changed = untrusted_code_files(directory)
    if not changed:
        return None
    return (
        f"Not loading the model: {', '.join(changed)} in '{directory}' missing "
        "or not the published files, so unknown code could run. Delete that folder to "
        "download it again, or set VT_ALLOW_UNVERIFIED_MODEL=1 if you changed "
        "them yourself.")


def is_local_model_complete(directory=None):
    """Deprecated alias for ``is_model_complete("cohere", directory)``."""
    return is_model_complete("cohere", directory)


def _http_get(url, dest, descr):
    """Stream `url` into `dest` with retries, returning bytes downloaded."""
    if not url.startswith("https://"):
        raise ValueError(f"Model download URL must use https://, got {url!r}")
    socket.setdefaulttimeout(60)
    last_err = None
    last_pct = -1
    for attempt in range(1, 4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "vt-model-installer/1.0"})
            with _urlopen(req, timeout=120) as resp:
                total = int(resp.headers.get("Content-Length") or 0)
                done = 0
                with open(dest, "wb") as f:
                    while True:
                        chunk = resp.read(1 << 20)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        if total:
                            pct = int(100.0 * done / total)
                            # notify at 5% steps (both the UI handler and stdout)
                            if pct != last_pct and (pct % 5 == 0 or pct >= 100):
                                last_pct = pct
                                _notify("Downloading model", pct,
                                        f"Downloading {descr}: {done/1e9:.2f}/{total/1e9:.2f} GB")
            if total and done != total:
                # A short read is a dropped connection, not a fatal one. Raise
                # (an OSError, so the loop below retries) rather than install a
                # truncated part that will fail its SHA-256 anyway.
                raise ConnectionError(
                    f"short read: {done} of {total} bytes for {descr}")
            return done
        except (urllib.error.URLError, OSError, socket.timeout,
                http.client.HTTPException) as e:
            # IncompleteRead is an HTTPException, not an OSError: without it in
            # this tuple one blip mid-part aborted the whole install.
            last_err = e
            print(f"Download attempt {attempt}/3 for {url} failed: {e}", flush=True)
            time.sleep(2 * attempt)
    raise RuntimeError(f"Failed to download {url}: {last_err}")


def _sha256_file(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _parse_part_manifest(text, prefix):
    """Parse a SHA256SUMS body into {filename: sha256} for ``<prefix>.partN.xz``."""
    manifest = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            digest, name = line.split(None, 1)
        except ValueError:
            continue
        name = name.strip()
        if re.fullmatch(rf"{re.escape(prefix)}\.part\d+\.xz", name):
            manifest[name] = digest
    return manifest


def _fetch_part_manifest(base_url, prefix):
    """Download the SHA256SUMS file.

    Returns (manifest, resolved_url) where manifest is {filename: sha256} for
    *.partN.xz entries and resolved_url is the final URL after redirects (used
    to record the concrete release tag in SOURCE.json).
    """
    if not base_url.startswith("https://"):
        raise ValueError(f"Model release base must use https://, got {base_url!r}")
    sums_url = f"{base_url}/{prefix}.SHA256SUMS"
    data = None
    resolved_url = None
    last_err = None
    for attempt in range(1, 4):
        try:
            req = urllib.request.Request(sums_url, headers={"User-Agent": "vt-model-installer/1.0"})
            with _urlopen(req, timeout=120) as resp:
                resolved_url = resp.geturl()
                data = resp.read()
            break
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (404, 410):
                # Release asset missing (e.g. latest release does not mirror model weights):
                # fast-fail immediately so fallback candidates can be tried with zero delay.
                break
            print(f"Manifest attempt {attempt}/3 for {sums_url} failed: {e}", flush=True)
            time.sleep(2 * attempt)
        except (urllib.error.URLError, OSError, socket.timeout,
                http.client.HTTPException) as e:
            last_err = e
            print(f"Manifest attempt {attempt}/3 for {sums_url} failed: {e}", flush=True)
            time.sleep(2 * attempt)
    if data is None:
        raise RuntimeError(f"Failed to download {sums_url}: {last_err}")
    return _parse_part_manifest(data.decode("utf-8", "replace"), prefix), resolved_url


def _ancestor_argv0(limit=4):
    """``argv[0]`` of this process and its ancestors, nearest first (best effort).

    Linux only and entirely optional: any failure just ends the walk, because
    this is a hint for finding a bundle directory, not a requirement.
    """
    pid = os.getpid()
    for _ in range(limit):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                yield fh.read().split(b"\0", 1)[0].decode("utf-8", "replace")
            with open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="replace") as fh:
                pid = int(fh.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            return


def _appimage_dirs():
    """Directories an AppImage was launched from, as far as can be told.

    ``$APPIMAGE`` / ``$APPDIR`` are the documented signals, but the type-2
    runtime this project ships (nix-appimage) exports neither: verified against
    the released ``vt-x86_64.AppImage``, whose ``AppRun`` contains neither name.
    So the launched image is also found from the process that started us -- the
    kernel execs the AppImage, making its path that process's ``argv[0]``.
    """
    for env, take_dirname in (("APPIMAGE", True), ("APPDIR", False)):
        base = (os.environ.get(env) or "").strip()
        if base:
            yield os.path.dirname(os.path.abspath(base)) if take_dirname else base
    for arg0 in _ancestor_argv0():
        if arg0.lower().endswith(".appimage"):
            yield os.path.dirname(os.path.abspath(arg0))


def _local_model_source():
    """Locate an on-disk split bundle to install from, without the network.

    Returns ``(path, explicit)``. ``VT_MODEL_SOURCE_DIR`` / ``VT_MODEL_BUNDLE``
    is an explicit operator override and is used as-is even if it does not
    exist, so a typo surfaces instead of silently downloading. A
    ``model-bundle`` directory next to the executable, next to the running
    AppImage or the working directory is auto-detected, which is the USB-stick
    layout for airgapped installs.
    """
    override = (os.environ.get("VT_MODEL_SOURCE_DIR")
                or os.environ.get("VT_MODEL_BUNDLE") or "").strip()
    if override:
        return override, True
    candidates = [
        os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "model-bundle"),
    ]
    # A double-clicked AppImage runs from a read-only squashfs mount and its
    # ``sys.executable`` is the bundled interpreter, so look next to the
    # ``.AppImage`` file itself.
    for base in _appimage_dirs():
        candidates.append(os.path.join(base, "model-bundle"))
    candidates.append(os.path.join(os.getcwd(), "model-bundle"))
    for cand in candidates:
        if os.path.isdir(cand):
            return cand, False
    return None, False


def _read_local_manifest(bundle_dir, prefix):
    """Find and parse the SHA256SUMS inside a local bundle directory."""
    names = [f"{prefix}.SHA256SUMS", "SHA256SUMS", "SHA256SUMS.txt"]
    names += sorted(n for n in os.listdir(bundle_dir) if n.endswith(".SHA256SUMS"))
    for name in names:
        path = os.path.join(bundle_dir, name)
        if not os.path.isfile(path):
            continue
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            manifest = _parse_part_manifest(f.read(), prefix)
        if manifest:
            return manifest
    return {}


def _check_tar_members(tf, dest_path):
    """Refuse tar members that could escape ``dest_path``.

    A name check alone is not enough: a symlink member pointing outside the
    destination, followed by a regular member written *through* that link, passes
    every name check and ``extractall`` then writes outside the tree
    (CVE-2007-4559). Only plain files and directories are ever extracted from a
    model bundle, so links and special members are refused outright.

    Only the no-``data_filter`` path needs this; a Python new enough to have
    ``tarfile.data_filter`` gets the stdlib's own check instead.
    """
    for member in tf.getmembers():
        target = os.path.abspath(os.path.join(dest_path, member.name))
        if not (target == dest_path or target.startswith(dest_path + os.sep)):
            raise RuntimeError(f"Tar path traversal detected: {member.name!r}")
        if not (member.isfile() or member.isdir()):
            raise RuntimeError(
                f"Tar member {member.name!r} is a link or special file; refused")


def _extract_bundle_archive(path, dest):
    """Extract a .zip / .tar[.*] bundle into ``dest`` with path-traversal guards."""
    dest_path = os.path.abspath(dest)
    if path.lower().endswith(".zip"):
        import zipfile

        with zipfile.ZipFile(path) as zf:
            for member in zf.namelist():
                target = os.path.abspath(os.path.join(dest, member))
                if not (target == dest_path or target.startswith(dest_path + os.sep)):
                    raise RuntimeError(f"Zip slip path traversal detected: {member!r}")
            zf.extractall(dest)
        return
    if tarfile.is_tarfile(path):
        with tarfile.open(path, "r:*") as tf:
            if hasattr(tarfile, "data_filter"):
                tf.extractall(dest, filter="data")
            else:
                _check_tar_members(tf, dest_path)
                tf.extractall(dest)
        return
    raise RuntimeError(
        f"unsupported model bundle archive {path!r} (use a directory, .zip or .tar)")


def install_model_from_local_bundle(name, source, dest=None, revision=None):
    """Install the model registered as ``name`` from a local split bundle, offline.

    ``source`` is either a directory holding ``<asset_prefix>.partN.xz`` plus
    ``SHA256SUMS``, or a ``.zip`` / ``.tar[.*]`` archive containing them. The
    parts are verified, decompressed, concatenated and extracted exactly as the
    network installer does, so an airgapped host needs no extra tooling.
    """
    spec = _resolved_spec(name, revision)
    dest = dest or _models_dir_for(spec)
    prefix = spec.asset_prefix
    tmp_extract = None
    try:
        if os.path.isdir(source):
            bundle_dir = source
        elif os.path.isfile(source):
            tmp_extract = tempfile.mkdtemp(prefix="vt-model-bundle-")
            _extract_bundle_archive(source, tmp_extract)
            bundle_dir = tmp_extract
        else:
            raise FileNotFoundError(f"model bundle not found: {source}")

        manifest = _read_local_manifest(bundle_dir, prefix)
        if not manifest:
            raise RuntimeError(
                f"no {prefix}.partN.xz entries in any SHA256SUMS under {bundle_dir}")

        part_paths = {}
        for part_name in manifest:
            part = os.path.join(bundle_dir, part_name)
            if not os.path.isfile(part):
                raise FileNotFoundError(f"bundle {source!r} is missing {part_name}")
            part_paths[part_name] = part

        print(f"Installing {spec.display_name} model from local bundle {source} "
              f"({len(part_paths)} part(s))...", flush=True)
        return _assemble_parts(
            spec, part_paths, manifest, dest,
            origin=os.path.abspath(source), source_kind="local",
        )
    finally:
        if tmp_extract:
            shutil.rmtree(tmp_extract, ignore_errors=True)


def install_from_local_bundle(source, dest=None, revision=None):
    """Deprecated alias for ``install_model_from_local_bundle("cohere", ...)``."""
    return install_model_from_local_bundle("cohere", source, dest=dest,
                                           revision=revision)


#: Files added by the packager (scripts/prepare_model_release.py) to every bundle.
_BUNDLE_METADATA_FILES = {"LICENSE", "NOTICE"}


def _foreign_install_entries(spec, dest):
    """Relative entries under ``dest`` that this model's installer does not own.

    The installer replaces an incomplete destination with the verified staging
    tree. Before removing anything, check that every file there is one of the
    spec's package files, metadata, or provenance; an unknown file means this is
    probably the wrong directory (for example an ASR model folder) and must be
    refused, never deleted. Directories are allowed only as ancestors of those
    files.
    """
    allowed_files = set()
    allowed_dirs = set()
    owned = [
        *spec.package_files,
        *spec.digests.keys(),
        *_BUNDLE_METADATA_FILES,
        "SOURCE.json",
    ]
    for name in owned:
        rel = os.path.normpath(str(name)).replace("\\", "/")
        if rel in ("", ".") or os.path.isabs(rel) or rel.startswith("../"):
            continue
        allowed_files.add(rel)
        parent = os.path.dirname(rel)
        while parent:
            allowed_dirs.add(parent)
            parent = os.path.dirname(parent)

    # A same-repository SOURCE.json may list files from an older revision
    # (for example after an upstream file list changes). Treat those as owned
    # too, so upgrading a model is not blocked by its own previous install.
    try:
        import json
        with open(os.path.join(dest, "SOURCE.json"), encoding="utf-8") as handle:
            provenance = json.load(handle)
        if provenance.get("model") == spec.repo_id:
            prior = list((provenance.get("digests") or {}).keys())
            if provenance.get("model_safetensors_sha256"):
                prior.append("model.safetensors")
            for name in prior:
                rel = os.path.normpath(str(name)).replace("\\", "/")
                if rel in ("", ".") or os.path.isabs(rel) or rel.startswith("../"):
                    continue
                allowed_files.add(rel)
                parent = os.path.dirname(rel)
                while parent:
                    allowed_dirs.add(parent)
                    parent = os.path.dirname(parent)
    except (OSError, ValueError, TypeError):
        pass

    foreign = []
    for root, dirs, files in os.walk(dest, followlinks=False):
        rel_root = os.path.relpath(root, dest)
        if rel_root == ".":
            rel_root = ""
        for dirname in list(dirs):
            rel = f"{rel_root}/{dirname}".replace("\\", "/") if rel_root else dirname
            if os.path.islink(os.path.join(root, dirname)) or rel not in allowed_dirs:
                foreign.append(rel)
                dirs.remove(dirname)
        for filename in files:
            rel = f"{rel_root}/{filename}".replace("\\", "/") if rel_root else filename
            if os.path.islink(os.path.join(root, filename)) or rel not in allowed_files:
                foreign.append(rel)
    return sorted(foreign)


def _foreign_refusal_message(spec, dest, foreign):
    shown = ", ".join(str(item) for item in foreign[:5])
    more = f" (and {len(foreign) - 5} more)" if len(foreign) > 5 else ""
    return (
        f"Refusing to replace {dest} with the {spec.name} model: "
        f"it contains files that do not belong to this model: "
        f"{shown}{more}. Move or remove them first (nothing was deleted)."
    )


def _part_sort_key(filename: str):
    """Sort partN chunks numerically so part10 follows part9, not part1."""
    m = re.search(r"\.part(\d+)", filename)
    return (int(m.group(1)), filename) if m else (0, filename)


def _assemble_parts(spec, part_paths, manifest, dest, origin,
                    resolved_url=None, source_kind="remote"):
    """Verify, decompress, concatenate and extract verified parts into ``dest``.

    ``part_paths`` maps each manifest filename to an existing local path; the
    caller owns those files and they are never deleted here. ``origin`` is
    recorded in SOURCE.json (a release URL online, a filesystem path offline).
    Verification is driven by ``spec.digests`` and never assumes a particular
    filename, so a GGUF or ONNX artifact installs through this same path.
    """
    part_names = sorted(manifest, key=_part_sort_key)
    dest_parent = os.path.dirname(os.path.abspath(dest))
    os.makedirs(dest_parent, exist_ok=True)
    lock_dir = dest + ".lock"
    owns_lock = False
    try:
        os.mkdir(lock_dir)
        owns_lock = True
    except FileExistsError:
        # Another process is installing the same model. Wait briefly rather
        # than racing its rmtree: if it finishes, its install is the one to
        # use, and deleting a good install to rewrite an identical one is the
        # one outcome worth never risking.
        for _ in range(60):
            time.sleep(0.5)
            if is_model_complete(spec.name, dest):
                return dest
        # Then carry on anyway. The re-check before the rmtree below is what
        # actually protects a finished install, whereas giving up here would
        # leave a lock dropped by a killed installer blocking every later
        # attempt until someone deleted it by hand.
        print(f"Another install of {spec.display_name} looks stuck; continuing.", flush=True)
    tmp_root = tempfile.mkdtemp(prefix="vt-model-install-", dir=dest_parent)
    try:
        tar_path = os.path.join(tmp_root, "model.tar")
        # Decompress each verified part straight into one concatenated tar.
        with open(tar_path, "wb") as tar_out:
            for name in part_names:
                part_path = part_paths[name]
                digest = _sha256_file(part_path)
                if digest != manifest[name]:
                    raise RuntimeError(
                        f"SHA-256 mismatch for {name}: expected {manifest[name]}, "
                        f"got {digest}. Aborting (no partial install).")
                print(f"Verified {name} (sha256 ok). Decompressing...", flush=True)
                with lzma.open(part_path, "rb") as fin:
                    shutil.copyfileobj(fin, tar_out, 1 << 20)

        # Extract into a staging dir, then atomically move into place.
        staging = os.path.join(tmp_root, "extracted")
        allowed_dirs = {
            os.path.dirname(f) for f in spec.package_files if os.path.dirname(f)
        }
        expanded_dirs = set()
        for d in allowed_dirs:
            cur = d
            while cur:
                expanded_dirs.add(cur)
                cur = os.path.dirname(cur)

        with tarfile.open(tar_path, "r") as tf:
            _check_tar_members(tf, os.path.abspath(staging))
            for member in tf.getmembers():
                clean_name = os.path.normpath(member.name).replace("\\", "/")
                if clean_name in ("", "."):
                    continue
                if member.isdir():
                    if clean_name in expanded_dirs:
                        continue
                    raise RuntimeError(
                        f"Refusing archive directory {member.name!r}: not in "
                        f"{spec.name} package_files allowlist."
                    )
                if (clean_name not in spec.package_files
                        and clean_name not in _BUNDLE_METADATA_FILES):
                    raise RuntimeError(
                        f"Refusing archive member {member.name!r}: not in "
                        f"{spec.name} package_files allowlist."
                    )
            if hasattr(tarfile, "data_filter"):
                tf.extractall(staging, filter="data")
            else:
                tf.extractall(staging)
        # Verify every redistributed file against the spec's digest map. Nothing
        # assumes the artifact is called model.safetensors: a GGUF or ONNX spec
        # carries its own filenames and hashes.
        installed_digests = {}
        for fname, expected in spec.digests.items():
            path = os.path.join(staging, fname)
            if not os.path.exists(path):
                raise RuntimeError(
                    f"Extracted archive is missing {fname} (listed in the "
                    f"{spec.name} digest map). Aborting.")
            got = _sha256_file(path)
            if got not in accepted_digests(spec, fname):
                raise RuntimeError(
                    f"Extracted {fname} sha256 {got} does not match the "
                    f"expected {expected}. Aborting.")
            installed_digests[fname] = got
        if not is_model_complete(spec.name, staging):
            raise RuntimeError("Extracted model directory is missing required files.")

        if is_model_complete(spec.name, dest):
            # A concurrent install landed while we assembled. Keep it; ours is
            # an identical copy and the existing one is already loadable.
            return dest
        if os.path.isdir(dest):
            foreign = _foreign_install_entries(spec, dest)
            if foreign:
                raise RuntimeError(_foreign_refusal_message(spec, dest, foreign))
            shutil.rmtree(dest)
        shutil.move(staging, dest)
        _write_provenance(spec, dest, origin, resolved_url, source_kind=source_kind,
                          installed_digests=installed_digests)
        print(f"Model installed at {dest}. Loading fully offline from now on.\n"
              f"Origin recorded in {os.path.join(dest, 'SOURCE.json')}.")
        return dest
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
        if owns_lock:
            # Only ever remove our own lock: the not-owned path above proceeds
            # alongside another installer, whose lock must survive us.
            try:
                os.rmdir(lock_dir)
            except OSError:
                pass


def _print_manual_install_instructions(spec, dest):
    """Print clear instructions for manual model installation."""
    print("\n" + "=" * 68)
    print(f"  TO MANUALLY INSTALL THE {spec.display_name.upper()} MODEL:")
    print("  1. Download the split model parts and SHA256SUMS from GitHub:")
    print(f"     {_REPO_URL}/releases/tag/{spec.bundle_tag}")
    print("  2. Decompress and extract the archive directly into:")
    print(f"     {dest}")
    print(f"     (Required: {', '.join(spec.required_local)})")
    print("  Or set the VT_MODEL_DIR environment variable to your model folder.")
    print("=" * 68 + "\n", flush=True)


def ensure_model(name, dest=None, base_url=None, revision=None):
    """
    Make sure a loadable local copy of ``name`` exists at `dest`.

    Offline first: if a split bundle is present on disk (``VT_MODEL_SOURCE_DIR``
    or a ``model-bundle/`` directory next to the app), it is installed with no
    network. Otherwise the parts are fetched from the release assets.

    Returns the directory path on success (already there, or freshly installed),
    or None if auto-download is disabled / failed (caller may fall back to the
    Hugging Face path or surface an error).
    """
    spec = _resolved_spec(name, revision)
    dest = dest or _models_dir_for(spec)
    if is_model_complete(spec.name, dest):
        return dest
    _clear_install_error(spec.name)

    # Refuse a destination containing another model's files *before* fetching
    # anything, rather than downloading gigabytes only to fail at the swap.
    if os.path.isdir(dest):
        foreign = _foreign_install_entries(spec, dest)
        if foreign:
            message = _foreign_refusal_message(spec, dest, foreign)
            print(message, flush=True)
            _record_install_error(spec.name, message)
            return None

    # Airgapped path: install from a bundle carried on disk before ever
    # touching the network.
    local_source, explicit = _local_model_source()
    if local_source:
        try:
            installed = install_model_from_local_bundle(
                spec.name, local_source, dest=dest, revision=spec.revision)
        except Exception as e:
            message = f"Local model bundle install failed: {e}"
            print(message, flush=True)
            _record_install_error(spec.name, message)
            installed = None
        if installed:
            _clear_install_error(spec.name)
            return installed
        if explicit:
            # The operator pointed us at a specific bundle; do not silently fall
            # back to the network - that is the whole point of airgap.
            return None

    auto_env = os.environ.get("VT_AUTO_DOWNLOAD_MODEL", "").strip().lower()
    if auto_env in ("0", "false", "no", "off"):
        message = "VT_AUTO_DOWNLOAD_MODEL=0: skipping automatic model download."
        print(message, flush=True)
        _record_install_error(spec.name, message)
        _print_manual_install_instructions(spec, dest)
        return None

    if auto_env not in ("1", "true", "yes", "always"):
        # State the size *before* anything is fetched. With a terminal we also
        # ask; without one the header is still printed, so a user reading the
        # log is told what is about to be downloaded and how large it is.
        print("\n" + "-" * 68)
        print(f"  {spec.display_name} model weights are not installed.")
        print(f"  Target location: {dest}")
        print(f"  Download size: {spec.download_hint}.")
        print("-" * 68)
        if _can_prompt():
            try:
                ans = input("  Would you like to download them automatically from GitHub now? [Y/n]: ").strip().lower()
                if ans and ans not in ("y", "yes"):
                    message = "Automatic download cancelled."
                    print(f"  {message}")
                    _record_install_error(spec.name, message)
                    _print_manual_install_instructions(spec, dest)
                    return None
            except (EOFError, KeyboardInterrupt):
                message = "Download cancelled."
                print(f"\n  {message}")
                _record_install_error(spec.name, message)
                _print_manual_install_instructions(spec, dest)
                return None

    prefix = spec.asset_prefix
    primary_base = (base_url or _release_base(spec)).rstrip("/")
    candidates = _release_candidates(primary_base, spec.release_base)

    manifest = None
    resolved_url = None
    failures = []
    for cand in candidates:
        try:
            cand_manifest, cand_resolved = _fetch_part_manifest(cand, prefix)
        except Exception as e:
            failures.append(f"{cand}: {e}")
            continue
        if not cand_manifest:
            failures.append(
                f"{cand}: no {prefix}.partN.xz entries in its SHA256SUMS")
            continue
        # A manifest is uploaded before the parts it lists, so a bundle that is
        # mid-upload or was abandoned must never shadow a complete one. Confirm
        # every part is actually fetchable before committing to this candidate.
        missing = [n for n in sorted(cand_manifest)
                   if not _asset_exists(f"{cand}/{n}")]
        if missing:
            failures.append(
                f"{cand}: SHA256SUMS lists assets that are not present: "
                f"{', '.join(missing)}")
            continue
        manifest = cand_manifest
        resolved_url = cand_resolved
        base_url = cand
        break

    if not manifest:
        message = f"Could not fetch model manifest from release assets ({candidates})."
        print(message)
        for f in failures:
            print(f"  - {f}")
        _record_install_error(
            spec.name,
            f"{message} {failures[0]}" if failures else message,
        )
        _print_manual_install_instructions(spec, dest)
        return None
    print(f"Downloading {spec.display_name} model parts from {base_url} "
          f"({spec.license_name} release asset)...")

    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    tmp_root = tempfile.mkdtemp(prefix="vt-model-dl-", dir=os.path.dirname(os.path.abspath(dest)))
    try:
        part_paths = {}
        for part_name in sorted(manifest):
            part_xz = os.path.join(tmp_root, part_name)
            _http_get(f"{base_url}/{part_name}", part_xz, part_name)
            part_paths[part_name] = part_xz
        installed = _assemble_parts(
            spec, part_paths, manifest, dest,
            origin=base_url, resolved_url=resolved_url,
            source_kind="remote",
        )
        _clear_install_error(spec.name)
        return installed
    except Exception as e:
        message = f"Model auto-download failed: {e}"
        print(message, flush=True)
        _record_install_error(spec.name, str(e) or message)
        _print_manual_install_instructions(spec, dest)
        return None
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


#: Model names with a background install in flight, so a second utterance while
#: the first download is still running does not start a duplicate.
_async_inflight: set = set()
#: Model names whose "not installed" notice has already been reported to the UI,
#: so an utterance that keeps finding the model absent does not spam the status
#: line on every dictation.
_async_consent_notified: set = set()
_async_lock = threading.Lock()


def ensure_model_async(name, dest=None, base_url=None, revision=None, *,
                       consented=False, on_done=None):
    """Start installing ``name`` on a daemon thread; never blocks the caller.

    This is the first-use path for an optional, large model: the caller (a
    dictation, a settings change) must not wait for a ~462 MiB download, and the
    hotkey/UI threads must never block on one.

    Consent is explicit, because there is nowhere to ask from a background
    thread: a full-screen TUI owns the terminal, so an ``input()`` prompt would
    be invisible and would block on keystrokes the TUI is consuming.

    * ``consented=True`` - the user asked for this (the ``formatter-download``
      control verb), so start it.
    * prompting is possible (standalone use) - :func:`ensure_model` asks.
    * ``VT_AUTO_DOWNLOAD_MODEL`` is truthy - the user pre-consented.
    * otherwise - report the size and the explicit command through the status
      handler and start nothing. The first-use path therefore *stops* under the
      app's TUI rather than downloading; the verb is the way to proceed.

    Returns ``True`` when an install was started (or was already in flight),
    ``False`` when there is nothing to do - the model is already complete, no
    user-facing app is attached, or the download is waiting for consent.

    ``on_done(ok, reason=None)`` runs on the installer thread once a started
    install finishes. ``ok`` is true only when the model is installed and
    complete; on failure ``reason`` carries the installer's explanation when
    one is available. It is never called for an already-complete model or a
    consent refusal. Exceptions from the callback are swallowed: a broken UI
    hook must not turn a successful install into a failure.
    """
    spec = _resolved_spec(name, revision)
    dest = dest or _models_dir_for(spec)
    if is_model_complete(spec.name, dest):
        return False
    if _status_handler is None:
        return False

    with _async_lock:
        # An install already running is always success, whatever started it - the
        # check must come before the consent gate, or an utterance arriving while a
        # consented download is in flight would re-report "not installed".
        if spec.name in _async_inflight:
            return True
        needs_consent = (not consented and not _can_prompt()
                         and not _auto_download_enabled())
        if needs_consent:
            first_notice = spec.name not in _async_consent_notified
            _async_consent_notified.add(spec.name)
        else:
            _async_inflight.add(spec.name)

    if needs_consent:
        # No safe way to ask. Tell the user the size and how to proceed, once.
        if first_notice:
            _notify(
                CONSENT_STAGE, 0,
                f"{spec.display_name} model not installed "
                f"({spec.download_hint}); run \"{spec.name}-download\" to install it.",
            )
        return False

    def _install():
        ok = False
        reason = None
        try:
            installed = ensure_model(spec.name, dest=dest, base_url=base_url)
            ok = bool(installed) or is_model_complete(spec.name, dest)
            if not ok:
                reason = _install_error(spec.name)
        except Exception as exc:  # never raise into a daemon thread
            reason = str(exc) or type(exc).__name__
            logger.warning("Background install of the %s model failed: %s",
                           spec.display_name, exc)
            print(f"Background install of the {spec.display_name} model failed: {exc}",
                  flush=True)
        finally:
            with _async_lock:
                _async_inflight.discard(spec.name)
                _async_consent_notified.discard(spec.name)
        if on_done is not None:
            try:
                on_done(ok, reason)
            except Exception:
                logger.debug("model-download completion callback failed", exc_info=True)

    threading.Thread(target=_install, name=f"vt-model-install-{spec.name}",
                     daemon=True).start()
    return True


def ensure_local_cohere(dest=None, base_url=None, revision=REVISION):
    """Deprecated alias for ``ensure_model("cohere", ...)``."""
    return ensure_model("cohere", dest=dest, base_url=base_url, revision=revision)


if __name__ == "__main__":
    import argparse
    # The ✓/✕ markers below must not raise on a stream that cannot encode them
    # (legacy codepage, LANG=C, PYTHONIOENCODING=ascii). See console_text.
    import console_text
    console_text.harden_standard_streams()
    parser = argparse.ArgumentParser(
        prog="python -m src.model_download",
        description="Download and verify model assets from a GitHub release.",
    )
    parser.add_argument("--model", default="cohere",
                        help="Model to install, by registry name (default: cohere). "
                             "See `help --json`; the registry lives in this module.")
    parser.add_argument("--dest", default=None,
                        help="Target installation directory (default: the registry's target for --model)")
    parser.add_argument("--verify-only", action="store_true", help="Only verify existing local model files")
    parser.add_argument("--from", dest="source", default=None,
                        help="Install from a local split bundle (directory or .zip/.tar) instead of downloading")
    args = parser.parse_args()

    try:
        spec = get_spec(args.model)
    except KeyError as e:
        print(f"✕ {e}")
        sys.exit(2)

    target = args.dest or models_dir(args.model)
    if args.verify_only:
        problems = verify_model_digests(args.model, target)
        if not problems:
            print(f"✓ {spec.name.capitalize()} model at {target} is complete and verified.")
            sys.exit(0)
        else:
            print(
                f"✕ {spec.name.capitalize()} model at {target} failed verification: "
                + "; ".join(problems[:5])
            )
            sys.exit(1)

    if args.source:
        result = install_model_from_local_bundle(args.model, args.source, dest=target)
    else:
        result = ensure_model(args.model, dest=target)
    if result:
        print(f"✓ {spec.name.capitalize()} model ready at {result}")
        sys.exit(0)
    else:
        print("✕ Model download or verification failed.")
        sys.exit(1)
