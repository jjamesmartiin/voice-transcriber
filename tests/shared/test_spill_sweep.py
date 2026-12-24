"""Meeting audio left by a crashed run is removed; anything recent is not."""
import os
import time

import meeting


def test_only_day_old_spill_files_are_swept(tmp_path):
    stale, live, other = (tmp_path / n for n in
                          ("vt-meeting-a.f32", "vt-meeting-b.f32", "notes.f32"))
    for path in (stale, live, other):
        path.write_bytes(b"x")
    old = time.time() - meeting.STALE_SPILL_AGE_SEC - 60
    os.utime(stale, (old, old))
    os.utime(other, (old, old))

    capture = meeting.AudioSpillBuffer.__new__(meeting.AudioSpillBuffer)
    capture._directory = str(tmp_path)
    capture._sweep_stale_spills()

    assert not stale.exists()
    assert live.exists() and other.exists()
