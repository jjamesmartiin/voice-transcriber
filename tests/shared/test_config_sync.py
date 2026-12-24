#!/usr/bin/env python3
"""
Unit tests for configuration loading, saving, and TUI status bar synchronization.
"""

import os
import subprocess
import sys
import json
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../../src')))

import t2

from ._rust_source import rust_implementation


def test_env_overrides_apply_without_config_file(tmp_path, monkeypatch):
    nonexistent = tmp_path / "does_not_exist.yaml"
    monkeypatch.setenv("VT_CLEANUP_MODE", "off")
    monkeypatch.setenv("VT_PRESET", "gen_z")
    t2.load_audio_config(file_path=str(nonexistent))
    assert t2.get_cleanup_mode() == "off"
    assert t2.PUNCTUATION_MODE == "gen_z"


def test_save_audio_config_preserves_yaml_and_extra_keys(tmp_path, monkeypatch):
    # Setup temporary yaml config file
    yaml_config = tmp_path / "config.yaml"
    initial_data = {
        "api_key": "test_api_key_12345",
        "model_backend": "cohere",
        "is_muted": True,
        "auto_type": False,
        "ui_theme": "auto",
        "keep_bluetooth_handsfree": True,
    }

    import yaml
    yaml_config.write_text(yaml.dump(initial_data))

    # Point get_config_file() at our temp file so load_audio_config() doesn't
    # reset CONFIG_FILE back to the real live config (and clobber it)
    monkeypatch.setattr(t2, 'get_config_file', lambda: yaml_config)

    # Load config
    t2.load_audio_config()
    assert t2.IS_MUTED is True
    assert t2.AUTO_TYPE is False
    assert t2.MODEL_BACKEND == "cohere"
    assert t2.KEEP_BLUETOOTH_HANDSFREE is True

    # Modify settings
    t2.IS_MUTED = False
    t2.AUTO_TYPE = True
    t2.KEEP_BLUETOOTH_HANDSFREE = False

    # Save config
    t2.save_audio_config()

    # Verify YAML content preserved extra keys (api_key, ui_theme) and saved new values
    saved_content = yaml.safe_load(yaml_config.read_text())
    assert saved_content["api_key"] == "test_api_key_12345"
    assert saved_content["ui_theme"] == "auto"  # extra key preserved unchanged
    assert saved_content["is_muted"] is False
    assert saved_content["auto_type"] is True
    assert saved_content["model_backend"] == "cohere"  # preserved extra key (option removed)
    assert saved_content["keep_bluetooth_handsfree"] is False


def test_save_audio_config_json_format(tmp_path, monkeypatch):
    json_config = tmp_path / "audio_device_config.json"
    json_config.write_text(json.dumps({"custom_setting": 42}))

    monkeypatch.setattr(t2, 'get_config_file', lambda: json_config)

    t2.load_audio_config()
    t2.IS_MUTED = False
    t2.AUTO_TYPE = True
    t2.KEEP_BLUETOOTH_HANDSFREE = True
    t2.save_audio_config()

    saved_data = json.loads(json_config.read_text())
    assert saved_data["custom_setting"] == 42
    assert saved_data["is_muted"] is False
    assert saved_data["auto_type"] is True
    assert saved_data["keep_bluetooth_handsfree"] is True


def test_keep_bluetooth_handsfree_env_override(tmp_path, monkeypatch):
    yaml_config = tmp_path / "config.yaml"
    import yaml
    yaml_config.write_text(yaml.dump({"keep_bluetooth_handsfree": True}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: yaml_config)

    monkeypatch.setenv("VT_KEEP_BLUETOOTH_HANDSFREE", "0")
    t2.load_audio_config()
    assert t2.KEEP_BLUETOOTH_HANDSFREE is False

    monkeypatch.setenv("VT_KEEP_BLUETOOTH_HANDSFREE", "1")
    t2.load_audio_config()
    assert t2.KEEP_BLUETOOTH_HANDSFREE is True


def test_set_default_input_device_preserves_output_device(monkeypatch):
    """The setter must rewrite only the input slot of the host default.

    ``t2.sd`` is faked rather than importing the real ``sounddevice``: the real
    setter mutates the process-global PortAudio default, which would disturb the
    developer's actual audio setup and violates the hermetic shared-tier
    contract. This pins the tuple arithmetic in ``t2.set_default_input_device``.
    """

    class _FakeDefault:
        device = [0, 7]

    class _FakeSoundDevice:
        default = _FakeDefault()

    fake = _FakeSoundDevice()
    monkeypatch.setattr(t2, "sd", fake)

    t2.set_default_input_device(3)
    assert list(fake.default.device) == [3, 7]

    t2.set_default_input_device(None)
    assert list(fake.default.device) == [None, 7]


def test_set_default_input_device_handles_scalar_default(monkeypatch):
    """A scalar/absent ``sd.default.device`` must not raise; input is set and
    the output slot degrades to ``None``."""

    class _FakeDefault:
        device = None

    class _FakeSoundDevice:
        default = _FakeDefault()

    fake = _FakeSoundDevice()
    monkeypatch.setattr(t2, "sd", fake)

    t2.set_default_input_device(3)
    assert list(fake.default.device) == [3, None]


class FakeWirePlumberSettings:
    """Stateful stand-in for `wpctl settings` — WirePlumber's *persisted* config.

    Persistence is the whole point: the app borrows this global setting to keep
    Bluetooth headsets in hands-free mode, so it must give it back on exit
    instead of leaving the user's system reconfigured.
    """

    SETTING = "bluetooth.autoswitch-to-headset-profile"

    def __init__(self, autoswitch: bool = True, readable: bool = True):
        self.autoswitch = autoswitch
        self.readable = readable
        self.calls: list[list[str]] = []

    def run(self, cmd, *args, **kwargs):
        self.calls.append(list(cmd))
        if len(cmd) >= 2 and cmd[1] == "settings" and self.SETTING in cmd:
            if "-s" in cmd:  # write: wpctl settings -s <name> <value>
                self.autoswitch = cmd[cmd.index(self.SETTING) + 1] == "true"
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if cmd[-1] == self.SETTING:  # read
                if not self.readable:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
                value = "true" if self.autoswitch else "false"
                return subprocess.CompletedProcess(cmd, 0, stdout=f"Value: {value}\n", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    def writes(self):
        return [c for c in self.calls if "-s" in c]


@pytest.fixture
def wp_settings(monkeypatch, tmp_path):
    """Fake WirePlumber settings, with the exit hook captured instead of registered."""
    fake = FakeWirePlumberSettings()
    registered = []
    monkeypatch.setattr(subprocess, "run", fake.run)
    monkeypatch.setattr("shutil.which", lambda tool: "/usr/bin/" + tool)
    monkeypatch.setattr(t2, "_register_exit_hook", registered.append)
    monkeypatch.setattr(t2, "_bt_autoswitch_before", None)
    monkeypatch.setattr(t2, "_bt_restore_registered", False)
    # The borrow record is app state: keep it in the test's tmp dir, never in the
    # real per-user data dir (a test must not write the user's live state). The
    # env var is the seam that does it now - patching get_data_dir is no longer
    # enough, and this fixture is what taught us the record was reaching the real
    # data dir through every other test that started a recording.
    monkeypatch.setattr(t2, "get_data_dir", lambda: str(tmp_path))
    monkeypatch.setenv("VT_BT_BORROW_FILE", str(tmp_path / "bluetooth_autoswitch_borrowed.json"))
    fake.registered = registered
    return fake


def test_wireplumber_helpers(wp_settings):
    # Test query
    assert t2.get_wireplumber_bt_autoswitch() is True

    # Test setting policy (keep handsfree disables autoswitch)
    assert t2.apply_bluetooth_handsfree_policy(True) is True
    assert wp_settings.autoswitch is False
    assert any("bluetooth.autoswitch-to-headset-profile" in c and "false" in c for c in wp_settings.calls)

    # The setting is global and persisted, so it is restored when the app exits.
    assert len(wp_settings.registered) == 1
    wp_settings.registered[0]()
    assert wp_settings.autoswitch is True


def test_bt_policy_registers_the_exit_hook_only_once(wp_settings):
    t2.apply_bluetooth_handsfree_policy(True)
    t2.apply_bluetooth_handsfree_policy(True)
    assert len(wp_settings.registered) == 1


def test_bt_policy_does_not_write_when_already_correct(wp_settings):
    wp_settings.autoswitch = False
    t2.apply_bluetooth_handsfree_policy(True)
    assert wp_settings.writes() == []


def test_bt_policy_is_skipped_when_the_current_value_is_unknown(wp_settings):
    """Nothing to restore means the setting must be left alone, not changed blind."""
    wp_settings.readable = False
    assert t2.apply_bluetooth_handsfree_policy(True) is False
    assert wp_settings.autoswitch is True
    assert wp_settings.writes() == []


def test_bt_restore_is_a_noop_when_nothing_was_changed(wp_settings):
    assert t2.restore_bluetooth_autoswitch() is False
    assert wp_settings.calls == []


def test_bt_borrow_is_recorded_on_disk_and_cleared_when_returned(wp_settings, tmp_path):
    """The loan is persisted, so a killed process can still be undone later."""
    record = tmp_path / "bluetooth_autoswitch_borrowed.json"
    assert not record.exists()

    t2.apply_bluetooth_handsfree_policy(True)
    assert json.loads(record.read_text("utf-8")) == {"before": True}

    t2.restore_bluetooth_autoswitch()
    assert not record.exists(), "a returned loan must not look borrowed"


def test_bt_borrow_that_was_already_correct_records_nothing(wp_settings, tmp_path):
    """Nothing is borrowed, so nothing is written and nothing needs undoing."""
    wp_settings.autoswitch = False
    assert t2.apply_bluetooth_handsfree_policy(True) is True
    assert not (tmp_path / "bluetooth_autoswitch_borrowed.json").exists()


def test_a_borrow_left_by_a_killed_run_is_undone_on_the_next_start(wp_settings, tmp_path):
    """SIGKILL skips the exit hook; the next start must give the setting back.

    Without this the setting stays disabled forever after one crash while
    recording, which some apps surface as "no microphone at all" for every
    Bluetooth headset.
    """
    (tmp_path / "bluetooth_autoswitch_borrowed.json").write_text(
        json.dumps({"before": True}), encoding="utf-8")
    wp_settings.autoswitch = False  # what the dead run left behind

    assert t2.recover_stale_bluetooth_borrow() is True
    assert wp_settings.autoswitch is True
    assert not (tmp_path / "bluetooth_autoswitch_borrowed.json").exists()


def test_a_borrow_already_matching_the_system_is_simply_dropped(wp_settings, tmp_path):
    (tmp_path / "bluetooth_autoswitch_borrowed.json").write_text(
        json.dumps({"before": True}), encoding="utf-8")

    assert t2.recover_stale_bluetooth_borrow() is True
    assert wp_settings.writes() == []
    assert not (tmp_path / "bluetooth_autoswitch_borrowed.json").exists()


def test_an_unreadable_borrow_record_is_discarded_not_guessed(wp_settings, tmp_path):
    """A corrupt record must not be turned into a wpctl write."""
    (tmp_path / "bluetooth_autoswitch_borrowed.json").write_text("{not json", encoding="utf-8")

    assert t2.recover_stale_bluetooth_borrow() is False
    assert wp_settings.writes() == []
    assert not (tmp_path / "bluetooth_autoswitch_borrowed.json").exists()


def test_recovery_is_skipped_when_the_current_value_cannot_be_read(wp_settings, tmp_path):
    """wpctl unreadable means leave the record for a later run, not write blind."""
    (tmp_path / "bluetooth_autoswitch_borrowed.json").write_text(
        json.dumps({"before": True}), encoding="utf-8")
    wp_settings.readable = False

    assert t2.recover_stale_bluetooth_borrow() is False
    assert wp_settings.writes() == []
    assert (tmp_path / "bluetooth_autoswitch_borrowed.json").exists()


class TestInputDeviceIdentity:
    """A saved index is a number, not a microphone.

    PortAudio renumbers devices on every USB/Bluetooth hotplug, so an index that
    was PipeWire's processed source yesterday can be a raw ``hw:`` node today.
    That is the regression that silently degraded capture quality: the config
    said one device and the app opened another, with no error.
    """

    def _sd(self, monkeypatch, devices):
        class _FakeSD:
            default = type("D", (), {"device": (None, None)})()

            @staticmethod
            def query_devices(index=None):
                if index is None:
                    return devices
                if not 0 <= index < len(devices):
                    raise ValueError("no such device")
                return devices[index]

        monkeypatch.setattr(t2, "sd", _FakeSD)

    def _devices(self):
        return [
            {"name": "HD-Audio Generic: ALC257 Analog (hw:1,0)", "max_input_channels": 2},
            {"name": "acp-pdm-mach: - (hw:2,0)", "max_input_channels": 2},
            {"name": "default", "max_input_channels": 128},
        ]

    def test_the_same_device_at_the_same_index_matches(self, monkeypatch):
        self._sd(monkeypatch, self._devices())
        assert t2.input_index_matches_name(2, "default") is True

    def test_a_reused_index_does_not_match(self, monkeypatch):
        self._sd(monkeypatch, self._devices())
        assert t2.input_index_matches_name(2, "acp-pdm-mach: - (hw:2,0)") is False

    def test_a_vanished_index_does_not_match(self, monkeypatch):
        self._sd(monkeypatch, self._devices())
        assert t2.input_index_matches_name(9, "default") is False

    def test_silencing_stderr_cannot_invalidate_a_usable_device(self, monkeypatch, tmp_path):
        """Silencing is a nicety; failing to silence must not drop the microphone.

        Found on the macOS CI runner. Every device query runs inside
        ``silence_stderr()`` and interprets an exception as "that device is
        invalid", so a harness whose ``sys.stderr`` has no real fd (a capture
        object, a GUI host, some launchers) made every query look broken and the
        saved selection was silently discarded. The silencer is a no-op when it
        cannot redirect, so only the query's own failure counts.
        """
        import io

        class _NoFdStderr(io.StringIO):
            def fileno(self):
                raise io.UnsupportedOperation("no fd in this host")

        devices = [{"name": "fake-output", "max_input_channels": 0},
                   {"name": "Yeti", "max_input_channels": 1}]
        self._sd(monkeypatch, devices)
        monkeypatch.setattr(t2.sys, "stderr", _NoFdStderr())

        config = tmp_path / "config.yaml"
        config.write_text("primary_device_name: Yeti\ninput_device_index: 1\n")
        t2.load_audio_config(file_path=str(config))

        assert t2.INPUT_DEVICE_INDEX == 1, "a broken fd 2 must not cost the user their mic"
        assert t2.PRIMARY_DEVICE_NAME == "Yeti"

    def test_no_expectation_means_no_complaint(self, monkeypatch):
        self._sd(monkeypatch, self._devices())
        assert t2.input_index_matches_name(None, "default") is True
        assert t2.input_index_matches_name(2, None) is True

    def test_a_reused_index_is_re_resolved_by_name_on_load(self, monkeypatch, tmp_path):
        """The load path follows the name, not the number."""
        self._sd(monkeypatch, self._devices())
        config = tmp_path / "config.yaml"
        config.write_text(
            "input_device_index: 1\nprimary_device_name: default\n", encoding="utf-8"
        )
        monkeypatch.setattr(t2, "get_config_file", lambda: config)
        monkeypatch.setattr(t2, "set_default_input_device", lambda index: None)
        monkeypatch.setattr(t2, "apply_bluetooth_handsfree_policy", lambda *a, **k: False)
        monkeypatch.delenv("VT_INPUT_DEVICE_INDEX", raising=False)

        t2.load_audio_config(file_path=str(config))

        assert t2.PRIMARY_DEVICE_NAME == "default"
        assert t2.INPUT_DEVICE_INDEX == 2, "index 1 is a different microphone now"


def test_tui_status_bar_matches_settings():
    # TUI module was removed from production src/; skip gracefully when unavailable
    tui = pytest.importorskip("tui", reason="TUI module no longer shipped in src/")
    VoiceTranscriberTUI = tui.VoiceTranscriberTUI
    tui = VoiceTranscriberTUI()
    tui.set_active_device("Microphone USB")
    tui.set_config_state(
        backend="cohere",
        muted=False,
        auto_type=True,
        sound_theme="proximity",
        ui_theme="magenta"
    )

    assert tui.model_backend == "cohere"
    assert tui.is_muted is False
    assert tui.auto_type is True
    assert tui.ui_theme == "magenta"

    rendered = tui._render_status_bar()
    rendered_plain = rendered.plain

    assert "mic: Microphone USB" in rendered_plain
    assert "model: cohere" in rendered_plain
    assert "sound: on" in rendered_plain
    assert "auto-type" in rendered_plain


def test_toml_config_support(tmp_path, monkeypatch):
    import tomllib
    toml_file = tmp_path / "config.toml"
    toml_file.write_text("""
model_backend = "cohere"
is_muted = true
auto_type = false
punctuation_mode = "no_terminal_period"
number_digits = true

[dictionary]
deepseq = "Deepseek"
""")
    monkeypatch.setattr(t2, 'get_config_file', lambda: toml_file)

    t2.load_audio_config()
    assert t2.MODEL_BACKEND == "cohere"
    assert t2.PUNCTUATION_MODE == "no_terminal_period"
    assert t2.NUMBER_DIGITS is True

    # Test cycling punctuation mode
    new_mode = t2.cycle_punctuation_mode()
    assert new_mode == "no_punctuation"
    assert t2.PUNCTUATION_MODE == "no_punctuation"

    # Save to TOML
    t2.save_audio_config()

    # Re-read and check round-trip
    saved = tomllib.loads(toml_file.read_text())
    assert saved["punctuation_mode"] == "no_punctuation"
    assert saved["model_backend"] == "cohere"
    assert saved["dictionary"]["deepseq"] == "Deepseek"


def test_toml_dump_quotes_spaced_keys_and_roundtrips():
    """Regression: dictionary keys with spaces must be quoted, or the file is invalid TOML."""
    import tomllib

    cfg = {
        "model_backend": "cohere",
        "empty_value": None,
        "ratio": 0.5,
        "dictionary": {"deep seq": "Deepseek", "nixos": "NixOS", "x86 64": "x86_64"},
        "nested": {"a b": {"c d": "e"}},
    }
    dumped = t2._dump_toml(cfg)
    parsed = tomllib.loads(dumped)  # must not raise
    assert parsed["dictionary"] == cfg["dictionary"]
    assert parsed["nested"] == cfg["nested"]
    assert parsed["ratio"] == 0.5
    assert "empty_value" not in parsed


def test_toml_roundtrip_with_spaced_dictionary_key(tmp_path, monkeypatch):
    """Saving a config whose dictionary has spaced keys must stay loadable."""
    import tomllib

    toml_file = tmp_path / "config.toml"
    toml_file.write_text(
        'model_backend = "cohere"\n'
        'number_digits = false\n'
        'punctuation_mode = "full"\n'
        '\n'
        '[dictionary]\n'
        '"deep seq" = "Deepseek"\n'
        '"x86 64" = "x86_64"\n'
    )
    monkeypatch.setattr(t2, 'get_config_file', lambda: toml_file)
    t2.load_audio_config()
    t2.save_audio_config()  # previously produced invalid TOML

    parsed = tomllib.loads(toml_file.read_text())
    assert parsed["dictionary"]["deep seq"] == "Deepseek"
    assert parsed["dictionary"]["x86 64"] == "x86_64"
    assert parsed["punctuation_mode"] == "full"


def test_malformed_toml_is_not_silently_wiped(tmp_path, monkeypatch):
    """A bad TOML file must be left intact (and warned about), not reset to defaults."""
    toml_file = tmp_path / "config.toml"
    bad = 'model_backend = "cohere"\nthis is not toml =\n'
    toml_file.write_text(bad)
    monkeypatch.setattr(t2, 'get_config_file', lambda: toml_file)

    t2.load_audio_config()  # must not raise

    assert toml_file.read_text() == bad  # untouched


def test_a_truncated_config_is_backed_up_before_a_save_overwrites_it(tmp_path, monkeypatch):
    """An interrupted write must not cost the user their settings.

    Regression: the save was a truncating ``open(..., 'w')``, and the loader
    treated a file that failed to parse exactly like a missing one. A half-written
    file therefore reverted every setting and the next save rewrote it as pure
    defaults, with the original gone. The original is now preserved and named in
    the error.
    """
    config = tmp_path / "config.yaml"
    good = "ui_theme: magenta\npunctuation_mode: casual\ntyping_wpm: 85\n"
    config.write_text(good[: len(good) // 2])  # a write cut off mid-file
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)

    t2.load_audio_config()  # degrades to the shipped defaults, does not raise
    t2.set_typing_wpm(90)

    backups = list(tmp_path.glob("config.yaml.corrupt-*"))
    assert len(backups) == 1, "the unreadable file must be preserved, not overwritten"
    assert backups[0].read_text() == good[: len(good) // 2]
    assert not list(tmp_path.glob("*.tmp")), "no temp file may be left behind"
    import yaml
    saved = yaml.safe_load(config.read_text())
    assert saved["typing_wpm"] == 90
    assert config.read_text()  # the new file is valid YAML, not a stub


def test_a_bad_hotkeys_scalar_does_not_skip_the_rest_of_the_config(tmp_path, monkeypatch):
    """One typo'd key must not abort the whole load.

    ``parse_binds`` raised TypeError (not KeybindError) for a scalar, so it
    escaped the loader's narrow catch and every later setting silently kept its
    default.
    """
    config = tmp_path / "config.yaml"
    config.write_text("hotkeys: 12345\nui_theme: dark\ncleanup_mode: artifacts\n")
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)

    t2.load_audio_config()

    assert t2.UI_THEME == "dark"
    assert t2.CLEANUP_MODE == "artifacts"
    assert t2.keybinds.format_chord(t2.HOTKEY_BINDS[0].keys) == t2.keybinds.format_chord(
        t2.keybinds.DEFAULT_CHORD)


def test_punctuation_modes_in_post_processor():
    from post_processor import clean_speech_transcription, set_punctuation_mode

    sample = "Hello world, this is Voice Transcriber."

    # 1. Full mode
    set_punctuation_mode("full")
    assert clean_speech_transcription(sample, punctuation_mode="full") == "Hello world, this is Voice Transcriber."

    # 2. No terminal period (semi-formal)
    assert clean_speech_transcription(sample, punctuation_mode="no_terminal_period") == "Hello world, this is Voice Transcriber"
    assert clean_speech_transcription(sample, punctuation_mode="semi-formal") == "Hello world, this is Voice Transcriber"

    # 3. No punctuation / autocorrect
    assert clean_speech_transcription(sample, punctuation_mode="no_punctuation") == "Hello world this is Voice Transcriber"
    assert clean_speech_transcription(sample, punctuation_mode="autocorrect") == "Hello world this is Voice Transcriber"

    # 4. Aesthetic lowercase
    assert clean_speech_transcription(sample, punctuation_mode="aesthetic_lowercase") == "hello world, this is voice transcriber"

    # 5. Pure Gen Z / Lowercase no punctuation
    assert clean_speech_transcription(sample, punctuation_mode="lowercase_no_punctuation") == "hello world this is voice transcriber"
    assert clean_speech_transcription(sample, punctuation_mode="gen_z") == "hello world this is voice transcriber"


def test_output_mode_cycle(monkeypatch):
    monkeypatch.setattr(t2, 'AUTO_TYPE_AUTO_PUNCTUATE', True)
    t2.set_output_mode("clipboard")
    assert t2.get_output_mode() == "clipboard"
    assert t2.AUTO_TYPE is False

    # 1. clipboard -> type (auto-switches punctuation to full)
    t2.set_punctuation_mode("no_punctuation")
    assert t2.cycle_output_mode() == "type"
    assert t2.AUTO_TYPE is True
    assert t2.PUNCTUATION_MODE == "full"

    # 2. type -> type_fast (remains in full)
    assert t2.cycle_output_mode() == "type_fast"
    assert t2.AUTO_TYPE is True
    assert t2.PUNCTUATION_MODE == "full"

    # 3. type_fast -> clipboard
    assert t2.cycle_output_mode() == "clipboard"
    assert t2.AUTO_TYPE is False


def test_output_mode_config_sync(tmp_path, monkeypatch):
    yaml_config = tmp_path / "config.yaml"
    import yaml

    # Legacy paste migrates to type_fast
    yaml_config.write_text(yaml.dump({"output_mode": "paste"}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: yaml_config)

    t2.load_audio_config()
    assert t2.get_output_mode() == "type_fast"

    # Save with type_fast
    t2.set_output_mode("type_fast")
    t2.save_audio_config()

    saved = yaml.safe_load(yaml_config.read_text())
    assert saved["output_mode"] == "type_fast"

    # Test env override
    monkeypatch.setenv("VT_OUTPUT_MODE", "type")
    t2.load_audio_config()
    assert t2.get_output_mode() == "type"


def test_auto_type_trailing_space_config_and_toggle(tmp_path, monkeypatch):
    import yaml
    yaml_config = tmp_path / "config.yaml"
    yaml_config.write_text(yaml.dump({"auto_type_trailing_space": False}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: yaml_config)

    t2.load_audio_config()
    assert t2.get_auto_type_trailing_space() is False

    # Toggle to True
    t2.toggle_auto_type_trailing_space()
    assert t2.get_auto_type_trailing_space() is True
    t2.save_audio_config()

    saved = yaml.safe_load(yaml_config.read_text())
    assert saved["auto_type_trailing_space"] is True

    # Test env override
    monkeypatch.setenv("VT_AUTO_TYPE_TRAILING_SPACE", "0")
    t2.load_audio_config()
    assert t2.get_auto_type_trailing_space() is False


def test_auto_type_auto_punctuate_config_and_toggle(tmp_path, monkeypatch):
    import yaml
    yaml_config = tmp_path / "config.yaml"
    yaml_config.write_text(yaml.dump({"auto_type_auto_punctuate": False}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: yaml_config)

    t2.load_audio_config()
    assert t2.get_auto_type_auto_punctuate() is False

    # When auto_punctuate is False, cycling output mode must NOT force full punctuation
    t2.set_output_mode("clipboard")
    t2.set_punctuation_mode("no_punctuation")
    t2.cycle_output_mode()  # cycles to "type"
    assert t2.PUNCTUATION_MODE == "no_punctuation"

    # Toggle back to True
    t2.toggle_auto_type_auto_punctuate()
    assert t2.get_auto_type_auto_punctuate() is True
    t2.save_audio_config()

    saved = yaml.safe_load(yaml_config.read_text())
    assert saved["auto_type_auto_punctuate"] is True

    # When auto_punctuate is True, cycling output mode sets punctuation to full
    t2.set_output_mode("clipboard")
    t2.set_punctuation_mode("no_punctuation")
    t2.cycle_output_mode()
    assert t2.PUNCTUATION_MODE == "full"


def test_structure_mode_defaults_off_and_round_trips(tmp_path, monkeypatch):
    """The list-formatting setting persists, and "off" is the shipped default."""
    import yaml
    config = tmp_path / "config.yaml"
    config.write_text(yaml.dump({}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)

    t2.load_audio_config()
    assert t2.get_structure_mode() == "off"
    assert t2.get_effective_structure_mode() == "off"

    t2.set_structure_mode("blocks")
    assert t2.get_structure_mode() == "blocks"
    saved = yaml.safe_load(config.read_text())
    assert saved["structure_mode"] == "blocks"

    # A fresh load reads it back.
    t2.STRUCTURE_MODE = "off"
    t2.load_audio_config()
    assert t2.get_structure_mode() == "blocks"


def test_structure_mode_is_unknown_value_safe(tmp_path, monkeypatch):
    """An unrecognised value falls back to "off" rather than guessing."""
    import yaml
    config = tmp_path / "config.yaml"
    config.write_text(yaml.dump({"structure_mode": "wat"}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)

    t2.load_audio_config()
    assert t2.get_structure_mode() == "off"


def test_typing_downgrades_blocks_to_inline(tmp_path, monkeypatch):
    """A newline is an Enter keypress, so typed output never gets real breaks.

    The configured mode stays "blocks" (it is what the user chose, and what the
    settings modal shows); the *effective* mode is what reaches the
    post-processor, and it is "inline" whenever the text is being typed.
    """
    import yaml
    config = tmp_path / "config.yaml"
    config.write_text(yaml.dump({}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)
    t2.load_audio_config()

    import post_processor
    try:
        t2.set_structure_mode("blocks")

        t2.set_output_mode("type_fast")
        assert t2.get_structure_mode() == "blocks"
        assert t2.get_effective_structure_mode() == "inline"
        assert post_processor.get_structure_mode() == "inline"

        t2.set_output_mode("clipboard")
        assert t2.get_effective_structure_mode() == "blocks"
        assert post_processor.get_structure_mode() == "blocks"

        # Switching to a typing mode through the cycle path downgrades too.
        t2.cycle_output_mode()  # clipboard -> type
        assert t2.get_effective_structure_mode() == "inline"
        assert post_processor.get_structure_mode() == "inline"
    finally:
        t2.set_structure_mode("off")
        t2.set_output_mode("clipboard")


def test_cleanup_mode_defaults_full_and_round_trips(tmp_path, monkeypatch):
    """The cleanup setting persists, and "artifacts" is the shipped default."""
    import yaml

    import post_processor
    config = tmp_path / "config.yaml"
    config.write_text(yaml.dump({}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)

    t2.load_audio_config()
    assert t2.get_cleanup_mode() == "artifacts"
    # Loading publishes it to the post-processor, so the default is in force too.
    assert post_processor.get_cleanup_mode() == "artifacts"

    try:
        t2.set_cleanup_mode("full")
        assert t2.get_cleanup_mode() == "full"
        assert post_processor.get_cleanup_mode() == "full"
        assert yaml.safe_load(config.read_text())["cleanup_mode"] == "full"

        # A fresh load reads it back.
        t2.CLEANUP_MODE = "off"
        t2.load_audio_config()
        assert t2.get_cleanup_mode() == "full"

        # Cycling walks off -> artifacts -> full -> off.
        t2.set_cleanup_mode("off")
        assert t2.toggle_cleanup_mode() == "artifacts"
        assert t2.toggle_cleanup_mode() == "full"
        assert t2.toggle_cleanup_mode() == "off"
        assert post_processor.get_cleanup_mode() == "off"
    finally:
        t2.set_cleanup_mode("artifacts")


def test_cleanup_mode_env_override_and_unknown_value(tmp_path, monkeypatch):
    import yaml

    config = tmp_path / "config.yaml"
    config.write_text(yaml.dump({"cleanup_mode": "full"}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)

    monkeypatch.setenv("VT_CLEANUP_MODE", "off")
    t2.load_audio_config()
    assert t2.get_cleanup_mode() == "off"

    # An unrecognised value falls back to the default, not to "off": a typo must
    # not look like a deliberately disabled feature.
    monkeypatch.setenv("VT_CLEANUP_MODE", "nonsense")
    t2.load_audio_config()
    assert t2.get_cleanup_mode() == "artifacts"
    t2.set_cleanup_mode("artifacts")


def test_meeting_defaults_off_and_round_trips(tmp_path, monkeypatch):
    """The meeting toggle persists, and "off" is the shipped default."""
    import yaml
    config = tmp_path / "config.yaml"
    config.write_text(yaml.dump({}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)
    monkeypatch.delenv("VT_MEETING", raising=False)

    try:
        t2.load_audio_config()
        assert t2.get_meeting() == "off"

        t2.set_meeting("on")
        assert t2.get_meeting() == "on"
        assert yaml.safe_load(config.read_text())["meeting"] == "on"

        # A fresh load reads it back.
        t2.MEETING = "off"
        t2.load_audio_config()
        assert t2.get_meeting() == "on"
    finally:
        monkeypatch.delenv("VT_MEETING", raising=False)
        t2.set_meeting("off")


def test_meeting_is_unknown_value_safe(tmp_path, monkeypatch):
    """An unrecognised meeting value falls back to "off" (fail safe)."""
    import yaml
    config = tmp_path / "config.yaml"
    config.write_text(yaml.dump({"meeting": "wat"}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)
    monkeypatch.delenv("VT_MEETING", raising=False)

    t2.load_audio_config()
    assert t2.get_meeting() == "off"


def test_meeting_env_override_wins(tmp_path, monkeypatch):
    import yaml
    config = tmp_path / "config.yaml"
    config.write_text(yaml.dump({"meeting": "off"}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)

    try:
        monkeypatch.setenv("VT_MEETING", "on")
        t2.load_audio_config()
        assert t2.get_meeting() == "on"
    finally:
        monkeypatch.delenv("VT_MEETING", raising=False)
        t2.set_meeting("off")


def test_meeting_spill_default_round_trips_and_cycles(tmp_path, monkeypatch):
    import yaml
    config = tmp_path / "config.yaml"
    config.write_text(yaml.dump({}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)
    monkeypatch.delenv("VT_MEETING_SPILL_MINUTES", raising=False)

    try:
        t2.load_audio_config()
        assert t2.get_meeting_spill_minutes() == 10

        t2.set_meeting_spill_minutes(20)
        assert t2.get_meeting_spill_minutes() == 20
        assert yaml.safe_load(config.read_text())["meeting_spill_minutes"] == 20

        # An out-of-range or unparseable value keeps the shipped default rather
        # than disabling the memory cap.
        assert t2.set_meeting_spill_minutes(999) == 10
        assert t2.set_meeting_spill_minutes("ten") == 10

        t2.set_meeting_spill_minutes(5)
        assert t2.cycle_meeting_spill_minutes() == 10
        assert t2.cycle_meeting_spill_minutes() == 20
    finally:
        t2.set_meeting_spill_minutes(10)


def test_meeting_spill_env_override(tmp_path, monkeypatch):
    import yaml
    config = tmp_path / "config.yaml"
    config.write_text(yaml.dump({"meeting_spill_minutes": 10}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)

    try:
        monkeypatch.setenv("VT_MEETING_SPILL_MINUTES", "30")
        t2.load_audio_config()
        assert t2.get_meeting_spill_minutes() == 30
    finally:
        monkeypatch.delenv("VT_MEETING_SPILL_MINUTES", raising=False)
        t2.set_meeting_spill_minutes(10)


def test_meeting_setting_labels_are_stable():
    assert t2.meeting_setting_state("on") == (
        "Long, non-injecting capture", "[ON]", "green"
    )
    assert t2.meeting_setting_state("off") == (
        "Off: dictation only", "[OFF]", "dim white"
    )
    assert t2.meeting_setting_state("nonsense") == (
        "Off: dictation only", "[OFF]", "dim white"
    )
    assert t2.meeting_spill_setting_state(10) == (
        "Spills to disk past 10 min", "[SPILL]", "cyan"
    )


def test_meeting_elapsed_label():
    assert t2.meeting_elapsed_label(0) == "00:00"
    assert t2.meeting_elapsed_label(65) == "01:05"
    assert t2.meeting_elapsed_label(3600) == "1:00:00"
    assert t2.meeting_elapsed_label(3661) == "1:01:01"
    assert t2.meeting_elapsed_label("bogus") == "00:00"


def test_diarization_defaults_off_and_round_trips(tmp_path, monkeypatch):
    """The speaker-label toggle persists, and "off" is the shipped default."""
    import yaml
    config = tmp_path / "config.yaml"
    config.write_text(yaml.dump({}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)
    monkeypatch.delenv("VT_DIARIZATION", raising=False)

    try:
        t2.load_audio_config()
        assert t2.get_diarization() == "off"

        t2.set_diarization("on")
        assert t2.get_diarization() == "on"
        assert yaml.safe_load(config.read_text())["diarization"] == "on"

        t2.DIARIZATION = "off"
        t2.load_audio_config()
        assert t2.get_diarization() == "on"
    finally:
        monkeypatch.delenv("VT_DIARIZATION", raising=False)
        t2.set_diarization("off")


def test_diarization_is_unknown_value_safe(tmp_path, monkeypatch):
    """An unrecognised value falls back to "off": the pass loads a model."""
    import yaml
    config = tmp_path / "config.yaml"
    config.write_text(yaml.dump({"diarization": "maybe"}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)
    monkeypatch.delenv("VT_DIARIZATION", raising=False)

    t2.load_audio_config()
    assert t2.get_diarization() == "off"


def test_diarization_env_override_wins(tmp_path, monkeypatch):
    import yaml
    config = tmp_path / "config.yaml"
    config.write_text(yaml.dump({"diarization": "off"}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)

    try:
        monkeypatch.setenv("VT_DIARIZATION", "on")
        t2.load_audio_config()
        assert t2.get_diarization() == "on"
    finally:
        monkeypatch.delenv("VT_DIARIZATION", raising=False)
        t2.set_diarization("off")


def test_diarization_speakers_round_trips_and_cycles(tmp_path, monkeypatch):
    import yaml
    config = tmp_path / "config.yaml"
    config.write_text(yaml.dump({}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)
    monkeypatch.delenv("VT_DIARIZATION_SPEAKERS", raising=False)

    try:
        t2.load_audio_config()
        assert t2.get_diarization_speakers() == "auto"

        t2.set_diarization_speakers(3)
        assert t2.get_diarization_speakers() == 3
        assert yaml.safe_load(config.read_text())["diarization_speakers"] == 3

        # An out-of-range or unparseable hint keeps auto-detection rather than
        # guessing a count: a wrong hint is worse than none.
        assert t2.set_diarization_speakers(1) == "auto"
        assert t2.set_diarization_speakers(99) == "auto"
        assert t2.set_diarization_speakers("lots") == "auto"

        t2.set_diarization_speakers("auto")
        assert t2.cycle_diarization_speakers() == 2
        assert t2.cycle_diarization_speakers() == 3
        for _ in range(6):
            t2.cycle_diarization_speakers()
        assert t2.cycle_diarization_speakers() == 2  # 8 -> auto -> 2
    finally:
        t2.set_diarization_speakers("auto")


def test_speaker_count_validators_agree_on_the_2_to_8_range():
    """t2 and diarize must not disagree about what a valid hint is."""
    from voice_transcriber import diarize

    for value in (None, "auto", "none", "garbage", 0, 1, 2, 5, 8, 9, 100):
        normalized = t2.normalize_diarization_speakers(value)
        expected = None if normalized == "auto" else normalized
        assert diarize.parse_speakers(value) == expected, value


def test_diarization_speakers_env_override(tmp_path, monkeypatch):
    import yaml
    config = tmp_path / "config.yaml"
    config.write_text(yaml.dump({"diarization_speakers": "auto"}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)

    try:
        monkeypatch.setenv("VT_DIARIZATION_SPEAKERS", "4")
        t2.load_audio_config()
        assert t2.get_diarization_speakers() == 4
    finally:
        monkeypatch.delenv("VT_DIARIZATION_SPEAKERS", raising=False)
        t2.set_diarization_speakers("auto")


def test_the_diarization_model_list_matches_the_registry():
    """``t2.DIARIZATION_MODELS`` and the registry's ``model_ids`` are one fact.

    They are declared separately on purpose - ``t2`` must not import the
    registry at module scope - which leaves the pair held together only by a
    test. ``t2.FORMATTER_MODELS`` has had that comparison for a while
    (``test_formatter_settings.py``); the diarization half only had membership
    checks, so the two could drift apart while every test stayed green.
    """
    from voice_transcriber import model_download

    spec = model_download.get_spec("diarization")
    assert t2.DIARIZATION_MODELS == list(spec.model_ids), (
        f"t2.DIARIZATION_MODELS={t2.DIARIZATION_MODELS} but the registry says "
        f"{list(spec.model_ids)}; the lists are hand-kept and must agree")


def test_diarization_model_default_and_fallback(tmp_path, monkeypatch):
    """The model is a registry name; an unknown one warns and keeps the default."""
    import yaml
    config = tmp_path / "config.yaml"
    config.write_text(yaml.dump({}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)
    monkeypatch.delenv("VT_DIARIZATION_MODEL", raising=False)

    try:
        t2.load_audio_config()
        assert t2.get_diarization_model() == "diarization"
        assert t2.DIARIZATION_MODEL in t2.DIARIZATION_MODELS

        # Unknown -> the shipped default, never an empty/disabled value.
        assert t2.set_diarization_model("nope") == "diarization"
        assert t2.set_diarization_model("") == "diarization"
        assert t2.set_diarization_model(None) == "diarization"
    finally:
        t2.set_diarization_model(t2.DIARIZATION_DEFAULT_MODEL)


def test_diarization_model_env_override(tmp_path, monkeypatch):
    import yaml
    config = tmp_path / "config.yaml"
    config.write_text(yaml.dump({}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)

    try:
        monkeypatch.setenv("VT_DIARIZATION_MODEL", "diarization")
        t2.load_audio_config()
        assert t2.get_diarization_model() == "diarization"
    finally:
        monkeypatch.delenv("VT_DIARIZATION_MODEL", raising=False)
        t2.set_diarization_model(t2.DIARIZATION_DEFAULT_MODEL)


def test_diarization_setting_labels_are_stable():
    assert t2.diarization_setting_state("on") == (
        "Labels who said what in meeting transcripts", "[ON]", "green"
    )
    assert t2.diarization_setting_state("off") == (
        "Off: one speaker per transcript", "[OFF]", "dim white"
    )
    assert t2.diarization_setting_state("nonsense") == (
        "Off: one speaker per transcript", "[OFF]", "dim white"
    )
    assert t2.diarization_speakers_setting_state("auto") == (
        "Auto-detect the speaker count", "[AUTO]", "cyan"
    )
    assert t2.diarization_speakers_setting_state(3) == (
        "Expecting 3 speakers", "[3]", "cyan"
    )
    assert t2.diarization_model_setting_state("diarization") == (
        "Model: diarization", "[MODEL]", "cyan"
    )


def test_main_typing_formatting_options(monkeypatch):
    """Test that disabling trailing space and auto-punctuate works in main._do_process_recording."""
    from main import SimpleVoiceTranscriber
    from unittest.mock import MagicMock
    import numpy as np

    monkeypatch.setattr(t2, 'OUTPUT_MODE', 'type_fast')
    monkeypatch.setattr(t2, 'AUTO_TYPE_TRAILING_SPACE', False)
    monkeypatch.setattr(t2, 'AUTO_TYPE_AUTO_PUNCTUATE', False)

    app = SimpleVoiceTranscriber.__new__(SimpleVoiceTranscriber)
    app.recording = False
    app.copy_to_clipboard = False
    app._model_ready_event = MagicMock()
    app._model_ready_event.is_set.return_value = True
    app.model_load_error = None
    app.tui = MagicMock()
    app.visual_notification = MagicMock()
    app.clipboard_sink = MagicMock()
    app.start_time = 0.0
    app.release_time = 1.0
    app.last_finish_time = 0.0
    app.audio_frames = np.ones(16000, dtype=np.float32) * 0.05
    app.last_transcription = ""

    typed = []
    mock_hotkey = MagicMock()
    mock_hotkey.are_modifiers_pressed.return_value = False
    mock_hotkey.type_text.side_effect = lambda text, fast=False: typed.append(text) or True
    app.hotkey_system = mock_hotkey

    monkeypatch.setattr('main.process_audio_stream', lambda frames: ("hello world", 0.1))
    monkeypatch.setattr('main.copy_to_clipboard_crossplatform', lambda text, sink=None: True)

    app.process_recording()

    # Should NOT have trailing period and should NOT have trailing space
    assert len(typed) == 1
    assert typed[0] == "hello world"

    # Now enable trailing space and auto punctuate
    monkeypatch.setattr(t2, 'AUTO_TYPE_TRAILING_SPACE', True)
    monkeypatch.setattr(t2, 'AUTO_TYPE_AUTO_PUNCTUATE', True)
    app.audio_frames = np.ones(16000, dtype=np.float32) * 0.05
    typed.clear()

    app.process_recording()

    assert len(typed) == 1
    assert typed[0] == "hello world. "


def test_a_handler_whose_setter_does_not_persist_still_saves_the_config(tmp_path, monkeypatch):
    """Guard against an over-eager cleanup deleting the only save.

    ``t2.set_number_digits`` deliberately does not persist (it only sets the
    global and pushes to the post-processor), so the ``numbers`` control handler
    must write the config itself. If a future dedup pass removes that call the
    setting reaches only the post-processor and is lost on restart.
    """
    from main import SimpleVoiceTranscriber
    from unittest.mock import MagicMock
    import yaml

    cfg = tmp_path / "config.yaml"
    monkeypatch.setattr(t2, "get_config_file", lambda: cfg)
    monkeypatch.setattr(t2, "CONFIG_FILE", cfg)

    app = SimpleVoiceTranscriber.__new__(SimpleVoiceTranscriber)
    app.recording = False
    app.hotkey_system = None
    app.tui = MagicMock()
    app.tui.state = "READY"

    response = app.handle_control("numbers", {"value": "digits"})
    assert response["ok"] is True

    assert cfg.exists(), "the handler did not persist the config file"
    saved = yaml.safe_load(cfg.read_text())
    assert saved["number_digits"] == "digits"




# ---------------------------------------------------------------------------
# Structure-mode labels: the two frontends must advertise the same thing
# ---------------------------------------------------------------------------

RUST_SETTINGS_PICKER = (
    os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
    + "/tui-rs/src/settings_picker.rs"
)


@pytest.mark.parametrize("configured,effective,desc,badge,colour", [
    # Configuring "blocks" while typing is the interesting row: the engine
    # downgrades it to inline, so the row must not promise bullets on their own
    # lines. Python used to say exactly that; Rust already said this.
    ("blocks", "inline", "Typed text stays inline", "[PASTE]", "yellow"),
    ("blocks", "blocks", "Bullets on their own lines", "[BLOCKS]", "green"),
    ("inline", "inline", "Bullets on one line: - one. - two.", "[INLINE]", "cyan"),
    ("off", "off", "Flat prose (no list formatting)", "[OFF]", "dim white"),
])
def test_structure_setting_labels(configured, effective, desc, badge, colour):
    assert t2.structure_setting_state(configured, effective) == (desc, badge, colour)


def test_no_structure_label_advertises_a_formatting_not_in_force():
    """The regression this file exists to prevent.

    "Bullets on their own lines" is only true when the breaks will actually be
    emitted; under typing the configured blocks mode is downgraded to inline.
    """
    desc, badge, _ = t2.structure_setting_state("blocks", "inline")
    assert "own lines" not in desc
    assert badge == "[PASTE]"


def test_ratatui_structure_labels_match_python():
    """The ratatui modal renders these strings from another language.

    Pin its literals by source, scoped to the non-test half of the file: the
    Rust test repeats these strings, and matching those would let the real
    implementation drift. Mirrors the guard in tests/shared/test_mode_presets.py.
    """
    implementation = rust_implementation(RUST_SETTINGS_PICKER)
    assert "SettingKind::StructureMode" in implementation, (
        "could not find the structure row in tui-rs/src/settings_picker.rs - the "
        "parity guard is looking in the wrong place"
    )
    for configured, effective in [
        ("off", "off"), ("inline", "inline"),
        ("blocks", "blocks"), ("blocks", "inline"),
    ]:
        desc, badge, _ = t2.structure_setting_state(configured, effective)
        assert desc in implementation, (
            f"tui-rs/src/settings_picker.rs no longer shows {desc!r} "
            f"(structure_mode={configured}, effective={effective})"
        )
        assert badge in implementation, (
            f"tui-rs/src/settings_picker.rs no longer shows the {badge} badge"
        )


def test_ratatui_meeting_labels_match_python():
    """The ratatui modal renders the meeting rows from another language.

    Same source-scoped guard as the structure labels above: the Rust test
    repeats these strings, so only the non-test half of the file is searched.
    """
    implementation = rust_implementation(RUST_SETTINGS_PICKER)
    assert "SettingKind::MeetingMode" in implementation, (
        "could not find the meeting row in tui-rs/src/settings_picker.rs - the "
        "parity guard is looking in the wrong place"
    )
    assert "SettingKind::MeetingSpill" in implementation
    for mode in ("off", "on"):
        desc, badge, _ = t2.meeting_setting_state(mode)
        assert desc in implementation, (
            f"tui-rs/src/settings_picker.rs no longer shows {desc!r} "
            f"(meeting={mode})"
        )
        assert badge in implementation, (
            f"tui-rs/src/settings_picker.rs no longer shows the {badge} badge"
        )
    # The spill row's description is formatted at render time; pin the format
    # string and the static badge.
    assert "Spills to disk past {} min" in implementation
    assert t2.meeting_spill_setting_state(10)[1] in implementation


def test_ratatui_diarization_and_output_labels_match_python():
    """D5/D6: the new ratatui rows render the exact Python labels.

    Same source-scoped guard as the structure/meeting labels above. The row
    *titles* come from ``t2.MEETING_SETTINGS_TITLES`` (the settings menu reads
    the same constant), and the descriptions/badges come from the
    ``t2.*_setting_state()`` helpers the Rich modal uses, so neither language can
    drift without failing here.
    """
    implementation = rust_implementation(RUST_SETTINGS_PICKER)
    for kind in ("Diarization", "DiarizationSpeakers", "DiarizationModel",
                 "MeetingOutputDir", "MeetingOutputFormat"):
        assert f"SettingKind::{kind}" in implementation, (
            f"could not find SettingKind::{kind} in tui-rs/src/settings_picker.rs - "
            "the parity guard is looking in the wrong place")

    # Row titles, exactly as the Python settings menu shows them.
    for key, title in t2.MEETING_SETTINGS_TITLES.items():
        assert f'"{title}"' in implementation, (
            f"tui-rs/src/settings_picker.rs no longer titles the {key} row "
            f"{title!r}")

    # Literal labels, taken from Python so the two cannot disagree.
    for desc in (t2.diarization_setting_state("off")[0],
                 t2.diarization_setting_state("on")[0],
                 t2.diarization_speakers_setting_state("auto")[0]):
        assert desc in implementation, (
            f"tui-rs/src/settings_picker.rs no longer shows {desc!r}")
    # Interpolated labels: the Rust source holds the format string, so pin the
    # prefix the row is built from.
    for prefix in ("Model: ", "Saved to ", "Transcript form: "):
        assert prefix in implementation, (
            f"tui-rs/src/settings_picker.rs no longer shows {prefix!r}")

    # Every badge, taken from Python.
    for state in (t2.diarization_setting_state("off"),
                  t2.diarization_setting_state("on"),
                  t2.diarization_speakers_setting_state("auto"),
                  t2.diarization_model_setting_state("diarization"),
                  t2.meeting_output_dir_setting_state("/tmp/x"),
                  t2.meeting_output_format_setting_state("json")):
        assert state[1] in implementation, (
            f"tui-rs/src/settings_picker.rs no longer shows the {state[1]} badge")

    # The speaker-count row interpolates the count at render time.
    assert 'format!("Expecting {count} speakers")' in implementation
    for n in range(2, 9):
        assert f'"[{n}]"' in implementation

    # Commands the modal emits for the new rows.
    for command in ("cycle_diarization", "cycle_diarization_speakers",
                    "cycle_diarization_model", "cycle_meeting_output_format",
                    "set_meeting_output_dir"):
        assert command in implementation, f"ratatui no longer sends {command}"


def test_the_naming_decision_is_recorded():
    """A2: `off`/`inline`/`blocks` are canonical; the others are aliases.

    Kept as a test rather than a comment because the alternatives are tempting
    and the reasons are non-obvious:

    * `full` is already the canonical *cleanup* mode, and the same modal shows
      it as a "[FULL]" badge. Reusing it for structure would put two identical
      badges on two different axes in one list.
    * `bullets` describes how the output looks, but not the thing that makes
      this setting dangerous - `inline` never emits a newline and `blocks` does,
      and a newline is an Enter keypress in whatever window has focus. The
      canonical names encode the transport, which is the safety-relevant axis.

    Both alternatives are accepted as *input*, so nobody who thinks in terms of
    "bullets" is locked out.
    """
    from post_processor import normalize_structure_mode

    assert t2.STRUCTURE_MODES == ["off", "inline", "blocks"]
    assert normalize_structure_mode("bullets") == "blocks"
    assert normalize_structure_mode("full") == "blocks"
    assert normalize_structure_mode("lists") == "blocks"
    assert normalize_structure_mode("dashes") == "inline"
    assert normalize_structure_mode("single-line") == "inline"
    assert normalize_structure_mode("nonsense") == "off"


def test_both_python_tuis_accept_diarization_settings():
    """D6: every setting lands in both Python frontends, not just the modal."""
    from tui import VoiceTranscriberTUI
    from tui_ratatui import RatatuiTui

    tui = VoiceTranscriberTUI(ui_theme="cyan")
    tui.set_config_state(
        diarization="on", diarization_speakers=3, diarization_model="diarization"
    )
    assert tui.diarization == "on"
    assert tui.diarization_speakers == 3
    assert tui.diarization_model == "diarization"

    rat = RatatuiTui.__new__(RatatuiTui)
    sent = []
    rat._send = lambda msg: sent.append(msg)
    rat.set_config_state(
        diarization="on", diarization_speakers=3, diarization_model="diarization"
    )
    assert sent and sent[-1]["t"] == "cfg"
    assert sent[-1]["diarization"] == "on"
    assert sent[-1]["diarization_speakers"] == 3
    assert sent[-1]["diarization_model"] == "diarization"


def test_ratatui_cycle_commands_reach_the_engine():
    """D6: the ratatui settings modal's cycle commands are wired to callbacks."""
    from tui_ratatui import RatatuiTui

    rat = RatatuiTui.__new__(RatatuiTui)
    calls = []
    rat.on_cycle_diarization = lambda: calls.append("diarization")
    rat.on_cycle_diarization_speakers = lambda: calls.append("speakers")
    rat.on_cycle_diarization_model = lambda: calls.append("model")

    for cmd in ("cycle_diarization", "cycle_diarization_speakers", "cycle_diarization_model"):
        rat._dispatch({"t": "cmd", "cmd": cmd})

    assert calls == ["diarization", "speakers", "model"]


# ---------------------------------------------------------------------------
# D5: meeting output location, form, and the speakers map
# ---------------------------------------------------------------------------

def test_meeting_output_dir_round_trips_and_env_override(tmp_path, monkeypatch):
    import yaml
    config = tmp_path / "config.yaml"
    config.write_text(yaml.dump({}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)
    monkeypatch.delenv("VT_MEETING_OUTPUT_DIR", raising=False)

    try:
        t2.load_audio_config()
        assert t2.get_meeting_output_dir() == "meetings"

        t2.set_meeting_output_dir("/tmp/custom-transcripts")
        assert t2.get_meeting_output_dir() == "/tmp/custom-transcripts"
        assert yaml.safe_load(config.read_text())["meeting_output_dir"] == "/tmp/custom-transcripts"

        # An empty value falls back to the shipped repo-relative default.
        assert t2.set_meeting_output_dir("") == "meetings"

        t2.MEETING_OUTPUT_DIR = "other"
        monkeypatch.setenv("VT_MEETING_OUTPUT_DIR", "/env/dir")
        t2.load_audio_config()
        assert t2.get_meeting_output_dir() == "/env/dir"
    finally:
        monkeypatch.delenv("VT_MEETING_OUTPUT_DIR", raising=False)
        t2.set_meeting_output_dir("meetings")


def test_meeting_output_format_round_trips_and_fails_safe(tmp_path, monkeypatch):
    import yaml
    config = tmp_path / "config.yaml"
    config.write_text(yaml.dump({}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)
    monkeypatch.delenv("VT_MEETING_OUTPUT_FORMAT", raising=False)

    try:
        t2.load_audio_config()
        assert t2.get_meeting_output_format() == "text"

        t2.set_meeting_output_format("json")
        assert t2.get_meeting_output_format() == "json"
        assert yaml.safe_load(config.read_text())["meeting_output_format"] == "json"

        # Markdown aliases canonicalise; an unknown form is the shipped one.
        assert t2.set_meeting_output_format("md") == "markdown"
        assert t2.set_meeting_output_format("wat") == "text"

        t2.set_meeting_output_format("text")
        assert t2.cycle_meeting_output_format() == "json"
        assert t2.cycle_meeting_output_format() == "markdown"
        assert t2.cycle_meeting_output_format() == "text"

        monkeypatch.setenv("VT_MEETING_OUTPUT_FORMAT", "markdown")
        t2.load_audio_config()
        assert t2.get_meeting_output_format() == "markdown"
    finally:
        monkeypatch.delenv("VT_MEETING_OUTPUT_FORMAT", raising=False)
        t2.set_meeting_output_format("text")


def test_meeting_output_labels_are_stable():
    assert t2.meeting_output_dir_setting_state("/tmp/x") == (
        "Saved to /tmp/x", "[DIR]", "cyan"
    )
    assert t2.meeting_output_format_setting_state("json") == (
        "Transcript form: json", "[FORM]", "cyan"
    )


def test_speaker_name_list_helpers():
    assert t2.normalize_speaker_names("Priya, Sam ,, ") == ["Priya", "Sam"]
    assert t2.normalize_speaker_names(["Priya", " Sam ", ""]) == ["Priya", "Sam"]
    assert t2.normalize_speaker_names(None) == []

    assert t2.add_speaker_name([], "Priya") == ["Priya"]
    assert t2.add_speaker_name(["Priya"], "Sam") == ["Priya", "Sam"]
    assert t2.add_speaker_name(["Priya", "Sam"], "Bo", 1) == ["Priya", "Bo", "Sam"]

    assert t2.rename_speaker_name(["Priya", "Sam"], 1, "Samuel") == ["Priya", "Samuel"]
    assert t2.rename_speaker_name(["Priya"], 5, "X") == ["Priya"]

    assert t2.remove_speaker_name(["Priya", "Sam"], 0) == ["Sam"]
    assert t2.remove_speaker_name(["Priya"], 9) == ["Priya"]

    assert t2.move_speaker_name(["A", "B", "C"], 0, 1) == ["B", "A", "C"]
    assert t2.move_speaker_name(["A", "B", "C"], 2, -1) == ["A", "C", "B"]
    assert t2.move_speaker_name(["A", "B"], 0, -5) == ["A", "B"]


def test_speaker_hooks_are_wired_and_the_map_is_metadata_not_config(tmp_path, monkeypatch):
    import yaml
    config = tmp_path / "config.yaml"
    config.write_text(yaml.dump({}))
    monkeypatch.setattr(t2, 'get_config_file', lambda: config)
    monkeypatch.delenv("VT_MEETING_OUTPUT_DIR", raising=False)

    stored = {"names": []}
    t2.register_speaker_hooks(get=lambda: stored["names"], set=lambda n: stored.update(names=n))
    try:
        assert t2.get_speaker_names() == []
        assert t2.set_speaker_names("Priya, Sam") is True
        assert stored["names"] == ["Priya", "Sam"]
        assert t2.get_speaker_names() == ["Priya", "Sam"]

        # Setting speaker names must never write app config: it is transcript
        # metadata, not a setting.
        before = config.read_text()
        t2.set_speaker_names("A,B,C")
        assert config.read_text() == before
    finally:
        t2.register_speaker_hooks(get=None, set=None)


def test_speaker_editor_key_map_reorders_on_uppercase_jk(monkeypatch):
    """Pin the editor's key handling, not just move_speaker_name: lowercase
    j/k select, uppercase J/K reorder (matching the Rust editor)."""
    state = {"names": ["A", "B", "C"]}
    monkeypatch.setattr(t2, "get_speaker_names", lambda: list(state["names"]))
    monkeypatch.setattr(
        t2, "set_speaker_names",
        lambda names: state.update(names=list(names)) or True,
    )

    def press(*keys):
        pending = iter(keys)
        monkeypatch.setattr(t2, "_read_key", lambda: next(pending))
        return t2.select_speaker_editor()

    assert press("J", "q") is True
    assert state["names"] == ["B", "A", "C"]  # J moved the selected name down

    state["names"] = ["A", "B", "C"]
    assert press("j", "j", "K", "q") is True
    assert state["names"] == ["A", "C", "B"]  # K moved the third name up

    # Lowercase j must move the selection, not reorder: deleting the selection
    # then removes the second name only.
    state["names"] = ["A", "B", "C"]
    press("j", "d", "q")
    assert state["names"] == ["A", "C"]


def test_both_python_tuis_expose_meeting_output_settings():
    from tui import VoiceTranscriberTUI
    from tui_ratatui import RatatuiTui

    tui = VoiceTranscriberTUI(ui_theme="cyan")
    tui.set_config_state(meeting_output_dir="/tmp/m", meeting_output_format="json")
    assert tui.meeting_output_dir == "/tmp/m"
    assert tui.meeting_output_format == "json"

    rat = RatatuiTui.__new__(RatatuiTui)
    sent = []
    rat._send = lambda msg: sent.append(msg)
    rat.set_config_state(meeting_output_dir="/tmp/m", meeting_output_format="json")
    assert sent[-1]["meeting_output_dir"] == "/tmp/m"
    assert sent[-1]["meeting_output_format"] == "json"


def test_closing_the_rich_settings_modal_without_changes_does_not_save(
    tmp_path, monkeypatch
):
    """Esc/q is a cancel/no-op, not a settings edit.

    It used to call save_audio_config unconditionally and return True, so the
    first-ever settings open followed by Esc created config/config.yaml and
    printed "Settings updated successfully!".
    """
    config = tmp_path / "config.yaml"
    monkeypatch.setattr(t2, "CONFIG_FILE", config)
    saves = []
    monkeypatch.setattr(
        t2, "save_audio_config",
        lambda *a, **k: saves.append(True),
    )
    monkeypatch.setattr(t2, "_read_key", lambda: "ESC")

    assert t2.select_settings_picker() is False
    assert saves == []
    assert not config.exists()


def test_ratatui_speaker_and_output_commands_reach_callbacks():
    from tui_ratatui import RatatuiTui

    rat = RatatuiTui.__new__(RatatuiTui)
    calls = []
    rat.on_cycle_meeting_output_format = lambda: calls.append("format")
    rat.on_set_meeting_output_dir = lambda path: calls.append(("dir", path))
    rat.on_open_speaker_editor = lambda: calls.append("editor")
    rat.on_set_speaker_names = lambda names: calls.append(("names", names))

    rat._dispatch({"t": "cmd", "cmd": "cycle_meeting_output_format"})
    rat._dispatch({"t": "cmd", "cmd": "set_meeting_output_dir", "path": "/tmp/x"})
    rat._dispatch({"t": "cmd", "cmd": "open_speaker_editor"})
    rat._dispatch({"t": "cmd", "cmd": "set_speakers", "speakers": ["Priya", "Sam"]})

    assert calls == [
        "format",
        ("dir", "/tmp/x"),
        "editor",
        ("names", ["Priya", "Sam"]),
    ]


def test_ratatui_meeting_capture_row_matches_python():
    """Both front ends can start a capture, with the same wording.

    Regression: the ratatui settings picker had no capture row at all — only the
    Rich modal did — so a meeting could not be started from the Rust front end and
    the meeting screen was unreachable there. Start-restart is the only way in.
    """
    implementation = rust_implementation(RUST_SETTINGS_PICKER)

    assert "SettingKind::MeetingCapture" in implementation, (
        "tui-rs/src/settings_picker.rs has no Meeting Capture row, so a meeting "
        "cannot be started from the ratatui front end"
    )
    # The static half of the Rich row's wording, from t2.py's meeting_capture
    # branch, plus the badge that says what activating it will do.
    for text in (
        "Switch Meeting Mode on first",
        "Start a meeting capture",
        "[START]",
        "[OFF]",
    ):
        assert text in implementation, (
            f"tui-rs/src/settings_picker.rs no longer shows {text!r}, which the "
            f"Rich settings modal does show for the same row"
        )
    # Same engine command from both front ends: the row is not a second path.
    assert '"toggle_meeting"' in implementation


# ---------------------------------------------------------------------------
# The single config-mirror entry point (audit section 3)
# ---------------------------------------------------------------------------
# ``t2`` used to republish each mirrored setting by hand from one of two
# whole-snapshot paths (config load and reset to defaults) that had drifted
# apart - one carried the custom dictionary, the other did not - so a setting
# added to either could silently miss the other. That is the divergence class
# behind bug A6. ``post_processor.apply_settings_from_config`` is now the only
# publisher. These guards drive the real setters ``t2`` mirrors (the ones listed
# in ``post_processor.CONFIG_MIRRORED_SETTERS``) rather than restating them in a
# second, hand-kept list, so adding a mirrored setting without wiring the apply
# entry point fails here.

def test_every_mirrored_setting_is_published_by_the_single_entry_point(monkeypatch):
    import post_processor as pp

    published = set()

    def make_spy(original):
        def spy(*args, **kwargs):
            # Record only: the real setter would overwrite this module's live
            # settings for every later test in the session, and a guard test has
            # no business mutating the state other test files read.
            published.add(original.__name__)
        return spy

    for _label, setter in pp.CONFIG_MIRRORED_SETTERS:
        monkeypatch.setattr(pp, setter.__name__, make_spy(setter))

    pp.apply_settings_from_config(
        language="en",
        number_mode="digits",
        serial_collapse=False,
        spell_command=False,
        punctuation_mode="gen_z",
        structure_mode="inline",
        cleanup_mode="artifacts",
        formatter_enabled=True,
        formatter_model="s1-mini",
        formatter_style="formal",
        formatter_context="email",
        dictionary={"spoken phrase": "SpokenPhrase"},
        contextual_rules=[{"target": "SpokenPhrase", "spoken": ["spoken phrase"]}],
    )

    missing = {
        setter.__name__ for _label, setter in pp.CONFIG_MIRRORED_SETTERS
    } - published
    assert not missing, (
        f"apply_settings_from_config did not publish {sorted(missing)}. Every "
        "setter in post_processor.CONFIG_MIRRORED_SETTERS must be applied there, "
        "or a setting will silently reach only one of the two t2 paths (the A6 "
        "divergence class)."
    )


def test_both_config_snapshot_paths_call_the_single_entry_point(tmp_path, monkeypatch):
    """load_audio_config and reset_to_defaults each publish the snapshot once."""
    import post_processor as pp

    cfg = tmp_path / "config.yaml"
    cfg.write_text("ui_theme: auto\n")
    monkeypatch.setattr(t2, "get_config_file", lambda: cfg)
    monkeypatch.setattr(t2, "CONFIG_FILE", cfg)
    # reset_to_defaults writes through save_audio_config() and assigns the t2
    # globals directly; keep both off the user's real config and restore them.
    monkeypatch.setattr(t2, "save_audio_config", lambda *a, **k: None)
    for name in t2.DEFAULT_SETTINGS:
        monkeypatch.setattr(t2, name, getattr(t2, name))
    monkeypatch.setenv("VT_LANGUAGE", os.environ.get("VT_LANGUAGE", "en"))

    applies = []
    counts = {}
    real_apply = pp.apply_settings_from_config

    def make_counter(setter):
        def counter(*args, **kwargs):
            # Record only, for the same reason as the test above: actually
            # applying the snapshot would leave this module's live settings
            # changed for every test that runs afterwards.
            counts[setter.__name__] = counts.get(setter.__name__, 0) + 1
        return counter

    for _label, setter in pp.CONFIG_MIRRORED_SETTERS:
        monkeypatch.setattr(pp, setter.__name__, make_counter(setter))

    def spy(**kwargs):
        applies.append(kwargs)
        return real_apply(**kwargs)
    monkeypatch.setattr(pp, "apply_settings_from_config", spy)

    t2.load_audio_config()
    assert len(applies) == 1, f"config load published the snapshot {len(applies)} times"
    # A load must hand the dictionary through so an external file or inline map
    # reaches the post-processor.
    assert "dictionary" in applies[0] and "dictionary_file" in applies[0]
    # No setter is published twice: a hand-written per-setting call alongside the
    # aggregate would show up here as a count of two.
    assert all(n <= 1 for n in counts.values()), f"load published directly: {counts}"
    assert counts.get("set_number_digits_mode") == 1
    assert counts.get("set_spell_command") == 1

    applies.clear()
    counts.clear()
    t2.reset_to_defaults()
    assert len(applies) == 1, f"reset published the snapshot {len(applies)} times"
    # Reset deliberately leaves the custom dictionary untouched.
    assert "dictionary" not in applies[0] and "dictionary_file" not in applies[0]
    assert all(n <= 1 for n in counts.values()), f"reset published directly: {counts}"
    assert counts.get("set_number_digits_mode") == 1


def test_a_vt_env_override_is_not_written_into_the_config_file(tmp_path, monkeypatch):

    """`VT_IS_MUTED=0 vt` must not become the user's saved default.

    ``_apply_env_overrides`` writes the value into the module globals and the save
    path serialises every global, so a one-off run silently changed the setting
    for every later run.
    """
    import yaml

    cfg = tmp_path / "config.yaml"
    cfg.write_text(yaml.dump({"is_muted": True, "typing_wpm": 40}), encoding="utf-8")
    monkeypatch.setattr(t2, "get_config_file", lambda: cfg)
    monkeypatch.setenv("VT_IS_MUTED", "0")

    t2.load_audio_config(file_path=str(cfg))
    assert t2.IS_MUTED is False, "the override must still apply to this run"

    t2.set_typing_wpm(55)  # any unrelated save
    saved = yaml.safe_load(cfg.read_text(encoding="utf-8"))

    assert saved["is_muted"] is True, "the env override was persisted"
    assert saved["typing_wpm"] == 55, "a normal setting must still be saved"


def test_reset_persists_settings_that_are_mirrored_into_env(tmp_path, monkeypatch):
    """Reset must persist language and enable_slm, not leave the old values.

    load/reset mirror VT_LANGUAGE and VT_ENABLE_SLM into os.environ for the
    ASR backend. The save path mistook those mirrors for user overrides and
    preserved the previous file values, so a reset silently reverted on the
    next launch.
    """
    import os

    import yaml

    saved_env = {k: os.environ.get(k) for k in ("VT_LANGUAGE", "VT_ENABLE_SLM")}
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        yaml.dump({"language": "fr", "enable_slm": True}), encoding="utf-8"
    )
    monkeypatch.setattr(t2, "get_config_file", lambda: cfg)
    monkeypatch.delenv("VT_LANGUAGE", raising=False)
    monkeypatch.delenv("VT_ENABLE_SLM", raising=False)
    try:
        t2.load_audio_config(file_path=str(cfg))
        assert t2.LANGUAGE == "fr"
        assert t2.ENABLE_SLM is True

        t2.reset_to_defaults()

        saved = yaml.safe_load(cfg.read_text(encoding="utf-8"))
        assert saved["language"] == t2.DEFAULT_SETTINGS["LANGUAGE"]
        assert saved["enable_slm"] is t2.DEFAULT_SETTINGS["ENABLE_SLM"]
        t2.load_audio_config(file_path=str(cfg))
        assert t2.LANGUAGE == t2.DEFAULT_SETTINGS["LANGUAGE"]
        assert t2.ENABLE_SLM is t2.DEFAULT_SETTINGS["ENABLE_SLM"]
    finally:
        for key, value in saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_reloading_a_config_is_not_clobbered_by_stale_env_mirrors(tmp_path, monkeypatch):
    """A previous load's VT_LANGUAGE/VT_ENABLE_SLM mirror is not a user override.

    Loading config B after config A used to re-apply A's mirrored language and
    SLM values from os.environ, ignoring B's file values.
    """
    import os

    import yaml

    saved_env = {k: os.environ.get(k) for k in ("VT_LANGUAGE", "VT_ENABLE_SLM")}
    a = tmp_path / "a.yaml"
    b = tmp_path / "b.yaml"
    a.write_text(yaml.dump({"language": "fr", "enable_slm": True}), encoding="utf-8")
    b.write_text(yaml.dump({"language": "de", "enable_slm": False}), encoding="utf-8")
    monkeypatch.delenv("VT_LANGUAGE", raising=False)
    monkeypatch.delenv("VT_ENABLE_SLM", raising=False)
    try:
        t2.load_audio_config(file_path=str(a))
        assert (t2.LANGUAGE, t2.ENABLE_SLM) == ("fr", True)
        t2.load_audio_config(file_path=str(b))
        assert (t2.LANGUAGE, t2.ENABLE_SLM) == ("de", False)
    finally:
        for key, value in saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_one_bad_value_does_not_skip_the_rest_of_the_config(tmp_path, monkeypatch):
    """A malformed value used to abort the load *before* the snapshot was published.

    `sound_theme: off` is read by YAML as a bool; the whole load then raised and
    the post-processor kept its defaults, so the settings UI and the cleaner
    disagreed for the entire run.
    """
    import yaml
    import post_processor as pp

    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        yaml.dump({"sound_theme": False, "formatter": "on", "cleanup_mode": "off"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(t2, "get_config_file", lambda: cfg)
    monkeypatch.setattr(t2, "apply_bluetooth_handsfree_policy", lambda *a, **k: False)

    t2.load_audio_config(file_path=str(cfg))

    assert t2.FORMATTER == "on"
    assert pp._FORMATTER_ENABLED is True, "the snapshot was not published"
    assert pp._CLEANUP_MODE == t2.CLEANUP_MODE


# ---------------------------------------------------------------------------
# The two paths the suite can no longer write (tests/conftest.py)
# ---------------------------------------------------------------------------

def test_the_config_path_can_be_overridden_by_the_environment(monkeypatch, tmp_path):
    """`VT_CONFIG_FILE` is how the session keeps tests off the live settings file.

    Without it, `get_config_file()` falls back to the per-user
    `audio_device_config.json` in a checkout with no `config/config.yaml` - the
    file a packaged install *and* a running engine share - so a test that called
    any `t2` setter silently rewrote the developer's microphone, output mode and
    theme, and still passed.
    """
    target = tmp_path / "elsewhere.yaml"
    monkeypatch.setenv("VT_CONFIG_FILE", str(target))
    assert t2.get_config_file() == target


def test_the_borrow_record_path_can_be_overridden_by_the_environment(monkeypatch, tmp_path):
    """Same shape for the Bluetooth borrow record; the WP tests use this seam."""
    target = tmp_path / "borrowed.json"
    monkeypatch.setenv("VT_BT_BORROW_FILE", str(target))
    assert t2._bt_borrow_file() == target


def test_loading_a_config_replaces_the_device_selection(monkeypatch, tmp_path):
    """A load must not inherit the microphone that was already selected.

    Found on the macOS CI runner: `load_audio_config` started from the existing
    module global, so the name-based re-resolution was skipped whenever an earlier
    test (or an earlier config) had left an index behind. The stale index then
    failed validation and the user's saved microphone was dropped - on Linux the
    test only passed because the global happened to be `None` there.
    """
    devices = [{"name": "fake-output", "max_input_channels": 0},
               {"name": "Yeti", "max_input_channels": 1}]

    class _FakeSD:
        default = type("D", (), {"device": (None, None)})()

        @staticmethod
        def query_devices(index=None):
            return devices if index is None else devices[index]

    monkeypatch.setattr(t2, "sd", _FakeSD)
    monkeypatch.setattr(t2, "INPUT_DEVICE_INDEX", 0)  # a stale selection in memory
    monkeypatch.setattr(t2, "PRIMARY_DEVICE_NAME", None)

    config = tmp_path / "config.yaml"
    config.write_text("primary_device_name: Yeti\ninput_device_index: 1\n")
    t2.load_audio_config(file_path=str(config))

    assert t2.PRIMARY_DEVICE_NAME == "Yeti"
    assert t2.INPUT_DEVICE_INDEX == 1, "the config's device must win over the stale global"


def test_stationary_mouse_setting_persists_and_is_exclusive(tmp_path, monkeypatch):
    import hal
    import hotkeys
    import json
    import t2
    from unittest.mock import Mock
    path = tmp_path / "mouse.json"
    path.write_text('{"middle_click_enabled": true, "unknown": 42}')
    monkeypatch.setenv("VT_CONFIG_FILE", str(path))
    monkeypatch.setattr(t2, "CONFIG_FILE", path)
    monkeypatch.setattr(hal, "supports_middle_click_latch", lambda: True)
    manager = Mock()
    manager.set_middle_click_latch.return_value = True
    monkeypatch.setattr(hotkeys, "_current_hotkey_instance", manager)
    t2.load_audio_config(path)
    assert not t2.MIDDLE_CLICK_LATCH_ENABLED
    t2.set_middle_click_latch(True)
    t2.save_audio_config()
    saved = json.loads(path.read_text())
    assert saved["middle_click_latch_enabled"] is True
    assert saved["middle_click_enabled"] is False
    assert saved["unknown"] == 42
    t2.load_audio_config(path)
    assert t2.MIDDLE_CLICK_LATCH_ENABLED
    t2.set_middle_click_enabled(True)
    assert not t2.MIDDLE_CLICK_LATCH_ENABLED
    assert t2.MIDDLE_CLICK_ENABLED
    manager.set_middle_click_latch.return_value = False
    with pytest.raises(ValueError, match="unavailable"):
        t2.set_middle_click_latch(True)
    assert t2.MIDDLE_CLICK_ENABLED and not t2.MIDDLE_CLICK_LATCH_ENABLED


def test_stationary_mouse_does_not_override_explicit_mouse_environment_off(tmp_path, monkeypatch):
    import hal
    import t2
    path = tmp_path / "mouse.json"
    path.write_text('{"middle_click_latch_enabled": true}')
    monkeypatch.setattr(hal, "supports_middle_click_latch", lambda: True)
    monkeypatch.setenv("VT_MIDDLE_CLICK_ENABLED", "0")
    t2.load_audio_config(path)
    assert not t2.MIDDLE_CLICK_LATCH_ENABLED
    assert not t2.MIDDLE_CLICK_ENABLED
    t2.save_audio_config()
    import json
    assert json.loads(path.read_text())["middle_click_latch_enabled"] is True
