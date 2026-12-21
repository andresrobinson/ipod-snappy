"""Host unit tests for tools/mini/mini_xf2_diag.py (XF2D v8 decoding, watch retries, stale detection)."""
import json
import struct
import sys

import mini_xf2_diag as diag


def _make_raw(
    seq: int,
    now_us: int = 1000,
    copied_at: int = 1005,
    magic: int = diag.MAGIC,
    owner: int = 1,
    decline: int = 0,
) -> bytes:
    words = [0] * diag.DIAG_WORDS
    words[0] = magic
    words[1] = diag.VERSION
    words[2] = diag.DIAG_SIZE
    words[3] = now_us
    words[93] = seq
    words[94] = copied_at
    words[95] = 1
    words[96] = 12
    words[97] = 2
    words[98] = 1
    words[99] = 0
    words[100] = (owner & 0xFF) | ((decline & 0xFF) << 8)
    words[101] = 250
    words[102] = 120
    words[103] = 40000
    words[104] = 85000
    words[105] = 2
    words[106] = 12345
    words[107] = 50000
    words[108] = 5000
    words[109] = 20000
    words[110] = 10000
    words[111] = 220500
    words[112] = 7
    words[113] = 4990
    words[114] = 11
    return struct.pack(f"<{diag.DIAG_WORDS}I", *words)


def test_decode_v8_fields():
    snap = diag.decode_diag(_make_raw(seq=7, now_us=5000, copied_at=5010, owner=1, decline=0))
    assert snap["magic"] == "XF2D"
    assert snap["version"] == 8
    assert snap["size"] == 460
    assert snap["seq"] == 7
    assert snap["copied_at"] == 5010
    assert snap["q_mbox_empty"] == 1
    assert snap["worker_ready_cnt"] == 12
    assert snap["worker_sleep_cnt"] == 2
    assert snap["worker_acquire_fail"] == 1
    assert snap["signal_fail_cnt"] == 0
    assert snap["track_owner"] == 1
    assert snap["track_owner_name"] == "native"
    assert snap["native_decline_reason"] == 0
    assert snap["native_decline_reason_name"] == "none"
    assert snap["decode_iters"] == 250
    assert snap["decode_yields"] == 120
    assert snap["decode_work_us"] == 40000
    assert snap["decode_wait_us"] == 85000
    assert snap["decode_wait_reason"] == 2
    assert snap["decode_wait_reason_name"] == "arena_full"
    assert snap["worker_cpu_us"] == 12345
    assert snap["wait_cop_flight_us"] == 50000
    assert snap["wait_pool_us"] == 5000
    assert snap["wait_arena_full_us"] == 20000
    assert snap["wait_other_us"] == 10000
    assert snap["arena_target"] == 220500
    assert snap["decode_exit_tag"] == 7
    assert snap["decode_exit_tag_name"] == "cop_yield"
    assert snap["usb_progress_at"] == 4990
    assert snap["spin_loop_id"] == 11
    assert snap["spin_loop_name"] == "usb_pace"

    declined = diag.decode_diag(_make_raw(seq=8, owner=2, decline=3))
    assert declined["track_owner"] == 2
    assert declined["track_owner_name"] == "stock"
    assert declined["native_decline_reason"] == 3
    assert declined["native_decline_reason_name"] == "policy_off"


def test_watch_retries_bad_reads_and_flags_stale(monkeypatch, tmp_path, capsys):
    # Sequence of raw responses: zero-magic (skip), empty (skip), seq=1 (fresh),
    # seq=1 (stale), seq=2 (fresh).
    responses = [
        _make_raw(seq=1, magic=0),
        b"",
        _make_raw(seq=1, now_us=100, copied_at=101),
        _make_raw(seq=1, now_us=100, copied_at=101),
        _make_raw(seq=2, now_us=200, copied_at=201),
    ]
    it = iter(responses)

    monkeypatch.setattr(diag, "find_sg", lambda: "/dev/sg_fake")
    monkeypatch.setattr(diag.c, "sg_exec", lambda sg, cdb, rx_len, timeout_ms: next(it))
    out_file = tmp_path / "watch.jsonl"
    monkeypatch.setattr(
        sys,
        "argv",
        ["mini_xf2_diag.py", "--watch", "5", "--interval", "0", "--out", str(out_file)],
    )

    rc = diag.main()
    assert rc == 0
    lines = [json.loads(line) for line in out_file.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 3
    assert [(r["seq"], r["stale"]) for r in lines] == [(1, False), (1, True), (2, False)]
    err = capsys.readouterr().err
    assert "bad XF2D magic 0x00000000" in err
    assert "truncated XF2D snapshot (0 bytes" in err
    assert "STALE XF2D read" in err
