"""Linux types through uinput; missing ydotool/xdotool is not a problem."""

from voice_transcriber import doctor, hal


def test_uinput_alone_is_enough(monkeypatch):
    monkeypatch.setattr(doctor.shutil, "which",
                        lambda name: "/bin/wl-copy" if name == "wl-copy" else None)
    monkeypatch.setattr(doctor.os, "access", lambda path, mode: True)
    result = doctor.check_clipboard_and_typing(hal.LINUX)
    assert result["has_typing"] and result["recommendation"] is None


def test_typing_tools_do_not_stand_in_for_uinput(monkeypatch):
    monkeypatch.setattr(doctor.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(doctor.os, "access", lambda path, mode: False)
    assert not doctor.check_clipboard_and_typing(hal.LINUX)["has_typing"]
