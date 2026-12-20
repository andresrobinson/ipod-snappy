#!/usr/bin/env python3
"""Check ARM control flow, memory accesses and cache coherence."""
import argparse
import hashlib
import json
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "tools"))
sys.path.insert(0, str(REPO_ROOT / "patch"))
import apply_patch  # noqa: E402
import fw_tool  # noqa: E402

PREFIX_14MIB = 14 * 1024 * 1024
OSOS_FILE_OFF = 0x00004600
STOCK_OSOS_LEN = 0x00735A00
PATCH_ROM_FILE_START = OSOS_FILE_OFF + STOCK_OSOS_LEN  # 0x0073a000
PATCH_ROM_FILE_END = PATCH_ROM_FILE_START + 0x00020000  # 0x0075a000
OSOS_DIR_CSUM_OFF = 0x0000421C


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def collect_allowed_osos_word_offs(patches: list[str]) -> set[int]:
    offs: set[int] = {x[0] for x in apply_patch.COMMON_BL_HOOKS}
    for p in patches:
        offs.update(x[0] for x in apply_patch.WORD_PATCHES.get(p, []))
        offs.update(x[0] for x in apply_patch.BL_HOOKS.get(p, []))
        offs.update(x[0] for x in apply_patch.B_HOOKS.get(p, []))
        offs.update(x[0] for x in apply_patch.PTR_HOOKS.get(p, []))
    return offs


def check_elf_symbols(elf_path: Path, is_release: bool) -> None:
    nm_bin = shutil.which("arm-none-eabi-nm")
    if not nm_bin:
        raise SystemExit("ERROR: arm-none-eabi-nm not found in PATH")
    out = subprocess.check_output([nm_bin, "-S", str(elf_path)], text=True)
    thumbs = [ln for ln in out.splitlines() if " $t" in ln or ln.endswith(" $t")]
    if thumbs:
        raise SystemExit(f"ERROR: Thumb symbols found in {elf_path}: {thumbs[:5]}")
    # Both registered images retain USB controls and reads.
    # Recording/battery/harness workers remain separate opt-in patches.
    scsi_sz = None
    for ln in out.splitlines():
        parts = ln.split()
        if len(parts) >= 4 and parts[3] == "hook_scsi_exec":
            scsi_sz = int(parts[1], 16)
            break
    if scsi_sz is None:
        raise SystemExit(f"ERROR: hook_scsi_exec symbol missing in {elf_path}")
    if scsi_sz < 400:
        raise SystemExit(f"ERROR: {elf_path} USB tools missing ({scsi_sz} B handler)")
    check_elf_masked_and_no_fs(elf_path)
    check_elf_no_precommit_noload(elf_path, is_release=is_release)
    check_elf_post_ui_xfade_abort(elf_path, is_release=is_release)
    check_elf_cop_coherence(elf_path)


LATCH_ONCE_ADDR = 0x1081DB30
LATCH_ONCE_MAGIC = 0x534E4F4E
PATCH_RAM_MIN = 0x10760000
PATCH_RAM_MAX = 0x107A0000


def patch_physical(addr: int) -> int:
    """Canonical physical cached alias, for checks on either NOLOAD alias."""
    return addr & ~0x04000000 if 0x14000000 <= addr < 0x18000000 else addr


def is_patch_address(addr: int) -> bool:
    return PATCH_RAM_MIN <= patch_physical(addr) < PATCH_RAM_MAX

# Fail closed before path-sensitive analysis can exhaust the host.
# Bounded native pixel/geometry diagnostic publication adds valid CFG states.
CFG_MAX_STATES = 200_000
CFG_MAX_STEPS = 500_000
CFG_MAX_PENDING = 20_000


def check_cfg_budget(entry, steps, seen, pending, location):
    if steps > CFG_MAX_STEPS or seen > CFG_MAX_STATES or pending > CFG_MAX_PENDING:
        raise SystemExit(
            f"ERROR: CFG search budget exceeded for {entry} at {location}: "
            f"steps={steps}/{CFG_MAX_STEPS}, states={seen}/{CFG_MAX_STATES}, "
            f"pending={pending}/{CFG_MAX_PENDING}; verification incomplete (fail closed)"
        )


INIT_ZERO_MAX_BYTES = 128 * 4  # FAILSAFE_INIT_ZERO_MAX_WORDS = 128 (512 B)

# Mid-function stock continuation targets jumped to via `ldr<cc> pc, =...` in naked fast_draw B_HOOKs.
FAST_DRAW_STOCK_CONTINUATIONS = frozenset({0x00121220, 0x00109A28, 0x00109B30, 0x00109924})

# Mid-function B_HOOKs entered with stock caller's {r3..fp, lr} frame already pushed at [sp+0..sp+36].
MID_FUNC_STOCK_FRAME_HOOKS = frozenset(
    {"hook_fast_fillrect_copy", "hook_fast_glyph_or", "hook_fast_glyph_and"}
)

ARM_COND_PRED_KEYS = ("Z", "CS", "MI", "VS", "HI", "GE", "GT")


def collect_known_stock_targets() -> set[int]:
    """Return verified 4-byte-aligned stock osos code targets allowed for pre-commit calls/tail calls."""
    targets: set[int] = set(FAST_DRAW_STOCK_CONTINUATIONS)

    def add_hook_orig(off: int, orig_word: int) -> None:
        if (orig_word & 0x0E000000) == 0x0A000000:
            imm24 = orig_word & 0xFFFFFF
            if imm24 & 0x800000:
                imm24 -= 0x1000000
            targets.add((off + 8 + (imm24 << 2)) & 0xFFFFFFFF)
        else:
            targets.add((off + 4) & 0xFFFFFFFF)

    for off, orig_w, _, _ in apply_patch.COMMON_BL_HOOKS:
        add_hook_orig(off, orig_w)
    for d in (apply_patch.BL_HOOKS, apply_patch.B_HOOKS):
        for items in d.values():
            for off, orig_w, _, _ in items:
                add_hook_orig(off, orig_w)
    for items in apply_patch.PTR_HOOKS.values():
        for _, orig_ptr, _, _ in items:
            targets.add(orig_ptr)

    stock_h_path = REPO_ROOT / "patch/stock_5g_v13.h"
    if stock_h_path.is_file():
        stock_h = stock_h_path.read_text(encoding="utf-8")
        for m in re.finditer(r"\(fn_[a-z0-9_]+_t\)\s*(0x[0-9a-fA-F]+)u?", stock_h):
            targets.add(int(m.group(1), 16))
        for m in re.finditer(
            r"\(\s*(?:void|int|uint\d+_t)\s*\*?\s*\(\*\)\s*\([^)]*\)\s*\)\s*(0x[0-9a-fA-F]+)u?",
            stock_h,
        ):
            targets.add(int(m.group(1), 16))
        for m in re.finditer(r"STOCK_(?:ALLOC_CLKBLK|MENU_RELOAD)\b[^\n]*?(0x[0-9a-fA-F]+)u?", stock_h):
            targets.add(int(m.group(1), 16))

    return {t for t in targets if 0 < t < STOCK_OSOS_LEN and (t & 3) == 0}


def check_elf_no_precommit_noload(elf_path: Path, is_release: bool) -> None:
    """Whole-image interprocedural pre-commit CFG & NOLOAD verifier.

    Starting from every pre-commit entry (all hooks reachable before commit, plus ui_is_up and
    xfade_is_active), follows all direct branches, BL calls, and tail branches across any function
    in the ELF, decodes 32-bit ARMv4T instructions directly from instruction words, rejects any
    unresolvable or unapproved indirect branch (unless it is a verified stock call / stock tail
    call), and rejects any reachable pre-commit load/store/literal to patch NOLOAD outside
    .bss.init_zero (as well as any pre-commit PATCH_RAM read, or any .bss.init_zero write outside
    ui_try_latch_post_dispatch).
    """
    nm_bin = shutil.which("arm-none-eabi-nm")
    objdump_bin = shutil.which("arm-none-eabi-objdump")
    if not nm_bin or not objdump_bin:
        raise SystemExit("ERROR: arm-none-eabi-nm / arm-none-eabi-objdump not found in PATH")

    nm_out = subprocess.check_output([nm_bin, "-n", "-S", str(elf_path)], text=True)
    syms: dict[str, int] = {}
    bss_syms: list[tuple[int, int, str]] = []
    global_text_syms: set[str] = set()
    for ln in nm_out.splitlines():
        parts = ln.split()
        if len(parts) < 3:
            continue
        addr = int(parts[0], 16)
        sym_type = parts[-2]
        name = parts[-1]
        syms[name] = addr
        if len(parts) == 4 and is_patch_address(addr):
            bss_syms.append((addr, addr + int(parts[1], 16), name))
        if sym_type == "T" and not name.startswith("__"):
            global_text_syms.add(name)


    for req in ("__patch_bss_start", "__patch_init_zero_start", "__patch_init_zero_end", "__patch_bss_end"):
        if req not in syms:
            raise SystemExit(f"ERROR: missing linker symbol {req} in {elf_path}")

    bss_start = syms["__patch_bss_start"]
    iz_start = syms["__patch_init_zero_start"]
    iz_end = syms["__patch_init_zero_end"]
    bss_end = syms["__patch_bss_end"]
    iz_bytes = iz_end - iz_start
    if (
        bss_start != 0x10761000
        or iz_start != 0x14760000
        or iz_bytes < 0
        or (iz_bytes & 3) != 0
        or not (iz_end <= 0x14761000 and bss_start <= bss_end <= PATCH_RAM_MAX)
    ):
        raise SystemExit(
            f"ERROR: invalid .bss.init_zero bounds 0x{iz_start:08x}..0x{iz_end:08x} in {elf_path}"
        )
    if iz_bytes > INIT_ZERO_MAX_BYTES:
        raise SystemExit(
            f"ERROR: .bss.init_zero is {iz_bytes} B (> {INIT_ZERO_MAX_BYTES} B masked cap) in {elf_path}"
        )
    if "__patch_xfade_zero_start" in syms or "__patch_xfade_zero_end" in syms:
        for req_xf in ("__patch_xfade_zero_start", "__patch_xfade_zero_end"):
            if req_xf not in syms:
                raise SystemExit(f"ERROR: missing linker symbol {req_xf} in {elf_path}")
        xf_start = syms["__patch_xfade_zero_start"]
        xf_end = syms["__patch_xfade_zero_end"]
        xf_bytes = xf_end - xf_start
        if (
            xf_start != iz_end
            or xf_bytes < 0
            or (xf_bytes & 3) != 0
            or xf_end > 0x14761000
            or xf_bytes > INIT_ZERO_MAX_BYTES
            or (iz_bytes + xf_bytes) > INIT_ZERO_MAX_BYTES
        ):
            raise SystemExit(
                f"ERROR: invalid .bss.xfade_init_zero bounds 0x{xf_start:08x}..0x{xf_end:08x} in {elf_path}"
            )
    patch_ram_end = max(PATCH_RAM_MAX, bss_end)

    def sym_of(addr: int) -> str:
        for s, e, n in bss_syms:
            if s <= addr < e:
                return f"{n}@0x{addr:08x}"
        return f"0x{addr:08x}"

    def is_patch_ram(v: object) -> bool:
        return v == "PATCH_TAINT" or (isinstance(v, int) and is_patch_address(v))

    def s32(v: int) -> int:
        return v - 0x100000000 if (v & 0x80000000) else v

    dis = subprocess.check_output(
        [objdump_bin, "-d", "-z", "-m", "armv4t", str(elf_path)], text=True
    )
    insns: list[tuple[int, int, str, str]] = []
    addr_to_idx: dict[int, int] = {}
    wmap: dict[int, int] = {}
    byname: dict[str, int] = {}
    cur_fname: str | None = None
    for ln in dis.splitlines():
        m_fn = re.match(r"^([0-9a-f]{8}) <([^>]+)>:$", ln)
        if m_fn:
            cur_fname = m_fn.group(2)
            byname[cur_fname] = int(m_fn.group(1), 16)
            continue
        m_ins = re.match(r"^\s*([0-9a-f]+):\s+([0-9a-f]{8})\s+(.*)$", ln)
        if m_ins and cur_fname is not None:
            a, w, t = int(m_ins.group(1), 16), int(m_ins.group(2), 16), m_ins.group(3).strip()
            addr_to_idx[a] = len(insns)
            wmap[a] = w
            insns.append((a, w, t, cur_fname))

    known_stock_targets = collect_known_stock_targets()
    violations: list[str] = []
    saw_ui_latch_gate = False

    def eval_cond(cc: int, flags: dict[str, bool] | None) -> bool | None:
        if cc == 0xE:
            return True
        if cc == 0xF:
            return False
        if not flags:
            return None
        v = flags.get(ARM_COND_PRED_KEYS[cc >> 1])
        if v is None:
            return None
        return v if (cc & 1) == 0 else (not v)

    def refine_flags(
        flags: dict[str, int | bool] | None,
        cc: int,
        holds: bool,
        regs_to_refine: dict[int, object] | None = None,
    ) -> tuple[tuple[str, int | bool], ...]:
        nf: dict[str, int | bool] = dict(flags) if flags else {}
        pkey = ARM_COND_PRED_KEYS[cc >> 1]
        pval = holds if (cc & 1) == 0 else (not holds)
        nf[pkey] = pval
        if pkey == "Z" and pval:
            nf["HI"] = False
            nf["GT"] = False
            zreg = nf.get("ZREG")
            if regs_to_refine is not None and isinstance(zreg, int):
                regs_to_refine[zreg] = 0
        return tuple(sorted(nf.items()))

    def drop_zregs(
        fl_tup: tuple[tuple[str, int | bool], ...] | None, modified: tuple[int, ...] | list[int]
    ) -> tuple[tuple[str, int | bool], ...] | None:
        if not fl_tup:
            return fl_tup
        for k, v in fl_tup:
            if k == "ZREG" and isinstance(v, int) and v in modified:
                return tuple((kk, vv) for kk, vv in fl_tup if kk != "ZREG") or None
        return fl_tup

    def make_sub_flags(v1: object, v2: object) -> tuple[tuple[str, int | bool], ...] | None:
        if (v1 == "NON_SNON" and v2 == LATCH_ONCE_MAGIC) or (
            v2 == "NON_SNON" and v1 == LATCH_ONCE_MAGIC
        ):
            return (("Z", False),)
        if isinstance(v1, int) and isinstance(v2, int):
            a32 = v1 & 0xFFFFFFFF
            b32 = v2 & 0xFFFFFFFF
            res = (a32 - b32) & 0xFFFFFFFF
            sa, sb, sr = s32(a32), s32(b32), s32(res)
            ovf = (sa >= 0 and sb < 0 and sr < 0) or (sa < 0 and sb >= 0 and sr >= 0)
            return (
                ("CS", a32 >= b32),
                ("GE", sa >= sb),
                ("GT", sa > sb),
                ("HI", a32 > b32),
                ("MI", bool(res & 0x80000000)),
                ("VS", ovf),
                ("Z", a32 == b32),
            )
        return None

    def make_add_flags(v1: object, v2: object) -> tuple[tuple[str, bool], ...] | None:
        if isinstance(v1, int) and isinstance(v2, int):
            a32 = v1 & 0xFFFFFFFF
            b32 = v2 & 0xFFFFFFFF
            full = a32 + b32
            res = full & 0xFFFFFFFF
            sa, sb, sr = s32(a32), s32(b32), s32(res)
            ovf = (sa >= 0 and sb >= 0 and sr < 0) or (sa < 0 and sb < 0 and sr >= 0)
            cs = full > 0xFFFFFFFF
            ge = (res >= 0x80000000) == ovf
            return (
                ("CS", cs),
                ("GE", ge),
                ("GT", ge and res != 0),
                ("HI", cs and res != 0),
                ("MI", bool(res & 0x80000000)),
                ("VS", ovf),
                ("Z", res == 0),
            )
        return None

    def make_logic_flags(
        res: object, carry_prev: bool | None = None
    ) -> tuple[tuple[str, bool], ...] | None:
        if isinstance(res, int):
            r32 = res & 0xFFFFFFFF
            out: dict[str, bool] = {"Z": r32 == 0, "MI": bool(r32 & 0x80000000)}
            if carry_prev is not None:
                out["CS"] = carry_prev
                out["HI"] = carry_prev and (r32 != 0)
            return tuple(sorted(out.items()))
        return None

    def eval_shifted_rm(w: int, pc_a: int, regs: dict[int, object], carry_in: bool | None) -> object:
        rm = w & 0xF
        by_reg = bool(w & 0x10)
        stype = (w >> 5) & 3
        vm: object = ((pc_a + 12) if by_reg else (pc_a + 8)) if rm == 15 else regs.get(rm)
        if not by_reg:
            sh: int | None = (w >> 7) & 0x1F
            if sh == 0 and stype == 0:
                return vm
        else:
            rs = (w >> 8) & 0xF
            vs: object = (pc_a + 8) if rs == 15 else regs.get(rs)
            if is_patch_ram(vs):
                return "PATCH_TAINT"
            sh = (vs & 0xFF) if isinstance(vs, int) else None

        if sh is None or not isinstance(vm, int):
            return "PATCH_TAINT" if is_patch_ram(vm) else None

        vm &= 0xFFFFFFFF
        if stype == 0:  # LSL
            return 0 if sh >= 32 else ((vm << sh) & 0xFFFFFFFF)
        if stype == 1:  # LSR
            if (not by_reg and sh == 0) or sh >= 32:
                return 0
            return (vm >> sh) & 0xFFFFFFFF
        if stype == 2:  # ASR
            if (not by_reg and sh == 0) or sh >= 32:
                return 0xFFFFFFFF if (vm & 0x80000000) else 0
            return (s32(vm) >> sh) & 0xFFFFFFFF
        # ROR / RRX
        if not by_reg and sh == 0:
            if carry_in is None:
                return None
            return (((1 if carry_in else 0) << 31) | (vm >> 1)) & 0xFFFFFFFF
        r = sh & 31
        return vm if r == 0 else (((vm >> r) | (vm << (32 - r))) & 0xFFFFFFFF)

    def addr_offset(base_v: object, off_v: object, add_up: bool) -> object:
        if isinstance(base_v, tuple) and base_v[0] == "SP" and isinstance(off_v, int):
            noff = base_v[1] + (off_v if add_up else -off_v)
            return ("SP", noff) if -4096 <= noff <= 256 else None
        if isinstance(base_v, int) and isinstance(off_v, int):
            return (base_v + (off_v if add_up else -off_v)) & 0xFFFFFFFF
        if is_patch_ram(base_v) or (add_up and is_patch_ram(off_v)):
            return "PATCH_TAINT"
        return None

    def prune_frame(regs: dict[int, object], frame: dict[int, object]) -> tuple[tuple[int, object], ...]:
        sp_v = regs.get(13)
        if not (isinstance(sp_v, tuple) and sp_v[0] == "SP"):
            return ()
        min_off = sp_v[1]
        return tuple(sorted((k, v) for k, v in frame.items() if k >= min_off and v is not None))

    def check_mem_span(
        entry_name: str,
        fn: str,
        pc_a: int,
        rw: str,
        eff: object,
        nbytes: int,
        can_write_iz: bool,
    ) -> None:
        is_read = rw in ("ldr", "ldm", "swp")
        is_write = rw in ("str", "stm", "swp")
        if eff == "PATCH_TAINT":
            violations.append(
                f"{entry_name}:{fn}@0x{pc_a:06x}: pre-commit {rw} via tainted PATCH_RAM pointer"
            )
            return
        if not isinstance(eff, int):
            return
        for delta in range(0, max(nbytes, 1)):
            ea = (eff + delta) & 0xFFFFFFFF
            raw_ea = ea
            ea = ea + 0x04000000 if PATCH_RAM_MIN <= ea < 0x10761000 else ea
            if is_patch_address(ea) and not iz_start <= ea < iz_end:
                violations.append(
                    f"{entry_name}:{fn}@0x{pc_a:06x}: pre-commit {rw} NOLOAD outside .bss.init_zero -> {sym_of(raw_ea)}"
                )
                return
            if iz_start <= ea < iz_end and (is_read or (is_write and not can_write_iz)):
                violations.append(
                    f"{entry_name}:{fn}@0x{pc_a:06x}: pre-commit {rw} PATCH_RAM before commit -> {sym_of(raw_ea)}"
                )
                return

    def analyze_entry(entry_name: str, allow_init_zero_writes: bool) -> set[object]:
        nonlocal saw_ui_latch_gate
        if entry_name not in byname:
            return set()
        start_idx = addr_to_idx[byname[entry_name]]
        full_iz_mask = (1 << ((iz_end - iz_start) >> 2)) - 1
        init_regs: tuple[tuple[int, object], ...] = ((13, ("SP", 0)), (14, "RET_ADDR"))
        # State: (idx, cstack, flags_tup, regs_tup, frame_tup, iz_zero_mask)
        # cstack element: (ret_idx, callee_entry_idx, caller_fn, caller_sp_off, caller_frame_tup)
        wl: list[
            tuple[
                int,
                tuple[tuple[int, int, str, int | None, tuple[tuple[int, object], ...]], ...],
                tuple[tuple[str, bool], ...] | None,
                tuple[tuple[int, object], ...],
                tuple[tuple[int, object], ...],
                int,
            ]
        ] = [(start_idx, (), None, init_regs, (), 0)]
        seen: set[tuple[object, ...]] = set()
        reg_val_seen: dict[tuple[int, tuple[int, ...], int], set[object]] = {}
        top_return_r0s: set[object] = set()

        steps = 0
        while wl:
            steps += 1
            check_cfg_budget("pre:" + entry_name, steps, len(seen), len(wl),
                             insns[wl[-1][0]][3] if 0 <= wl[-1][0] < len(insns) else "out of bounds")
            if len(violations) >= 64:
                break
            idx, cstack, f_tup, r_tup, fr_tup, iz_mask = wl.pop()
            if idx < 0 or idx >= len(insns):
                violations.append(f"{entry_name}: control flow fell out of bounds (idx={idx})")
                continue

            fn_at_idx = insns[idx][3]
            in_init_zero_fn = allow_init_zero_writes and (
                fn_at_idx == "ui_try_latch_post_dispatch"
                or any(ce[2] == "ui_try_latch_post_dispatch" for ce in cstack)
            )
            # About scans a fixed 100-byte stack buffer before UI commitment.
            # Enumerate its bounded counters rather than widening them to pointer taint.
            widen_cap = 160 if in_init_zero_fn else (128 if fn_at_idx == "hook_about_version" else 16)
            cstack_pcs = tuple(ce[0] for ce in cstack)
            regs = dict(r_tup)
            widened = False
            for rk, rv in list(regs.items()):
                if rk == 13:
                    continue
                s = reg_val_seen.setdefault((idx, cstack_pcs, rk), set())
                if len(s) >= widen_cap and rv not in s:
                    if is_patch_ram(rv) or isinstance(rv, int):
                        regs[rk] = "PATCH_TAINT"
                    else:
                        regs.pop(rk, None)
                    widened = True
                else:
                    s.add(rv)
            if widened:
                r_tup = tuple(sorted(regs.items()))

            st_key = (idx, cstack, f_tup, r_tup, fr_tup, iz_mask)
            if st_key in seen:
                continue
            seen.add(st_key)

            a, w, t, fn = insns[idx]
            if w == 0 or t.startswith(".word"):
                violations.append(f"{entry_name}:{fn}@0x{a:06x}: executed data/padding word ({t})")
                continue

            can_write_iz = in_init_zero_fn
            flags = dict(f_tup) if f_tup else None
            cc = (w >> 28) & 0xF
            if cc == 0xF:
                violations.append(
                    f"{entry_name}:{fn}@0x{a:06x}: unsupported unconditional-ext instruction 0x{w:08x} ({t})"
                )
                continue

            ce = eval_cond(cc, flags)
            if ce is False:
                wl.append((idx + 1, cstack, f_tup, r_tup, fr_tup, iz_mask))
                continue

            exec_f_tup = f_tup
            if ce is None:
                skip_regs = dict(regs)
                skip_f_tup = refine_flags(flags, cc, False, skip_regs)
                wl.append(
                    (idx + 1, cstack, skip_f_tup, tuple(sorted(skip_regs.items())), fr_tup, iz_mask)
                )
                exec_f_tup = refine_flags(flags, cc, True, regs)
                flags = dict(exec_f_tup)

            frame = dict(fr_tup)

            def push_seq(
                next_idx: int,
                next_flags: tuple[tuple[str, int | bool], ...] | None,
                next_regs: dict[int, object],
                next_frame: dict[int, object],
                next_iz_mask: int = iz_mask,
            ) -> None:
                wl.append(
                    (
                        next_idx,
                        cstack,
                        next_flags,
                        tuple(sorted(next_regs.items())),
                        prune_frame(next_regs, next_frame),
                        next_iz_mask,
                    )
                )

            def handle_pc_write(
                target_val: object,
                is_call: bool,
                cur_flags: tuple[tuple[str, bool], ...] | None,
                cur_regs: dict[int, object],
                cur_frame: dict[int, object],
            ) -> None:
                if target_val == "RET_ADDR" and not is_call:
                    if cstack:
                        ret_idx, _, _, caller_sp_off, caller_fr = cstack[-1]
                        ret_regs = dict(cur_regs)
                        ret_regs.pop(14, None)
                        if caller_sp_off is not None:
                            ret_regs[13] = ("SP", caller_sp_off)
                        else:
                            ret_regs.pop(13, None)
                        wl.append(
                            (
                                ret_idx,
                                cstack[:-1],
                                cur_flags,
                                tuple(sorted(ret_regs.items())),
                                caller_fr,
                                iz_mask,
                            )
                        )
                    else:
                        top_return_r0s.add(cur_regs.get(0))
                    return

                if isinstance(target_val, int):
                    if (target_val & 3) != 0:
                        violations.append(
                            f"{entry_name}:{fn}@0x{a:06x}: misaligned/Thumb indirect branch target 0x{target_val:08x} ({t})"
                        )
                        return
                    if target_val in addr_to_idx:
                        t_idx = addr_to_idx[target_val]
                        tw, tt = insns[t_idx][1], insns[t_idx][2]
                        if tw == 0 or tt.startswith(".word"):
                            violations.append(
                                f"{entry_name}:{fn}@0x{a:06x}: branch into data word at 0x{target_val:08x} ({t})"
                            )
                            return
                        if is_call:
                            if any(ce_i == t_idx or ret_i == idx + 1 for ret_i, ce_i, _, _, _ in cstack):
                                violations.append(
                                    f"{entry_name}:{fn}@0x{a:06x}: recursive pre-commit call to 0x{target_val:08x} ({t})"
                                )
                                return
                            sp_v = cur_regs.get(13)
                            cur_sp_off = (
                                sp_v[1] if (isinstance(sp_v, tuple) and sp_v[0] == "SP") else None
                            )
                            saved_fr = prune_frame(cur_regs, cur_frame)
                            callee_regs = dict(cur_regs)
                            callee_regs[13] = ("SP", 0)
                            callee_regs[14] = "RET_ADDR"
                            new_cs = cstack + ((idx + 1, t_idx, fn, cur_sp_off, saved_fr),)
                            wl.append(
                                (
                                    t_idx,
                                    new_cs,
                                    cur_flags,
                                    tuple(sorted(callee_regs.items())),
                                    (),
                                    iz_mask,
                                )
                            )
                        else:
                            wl.append(
                                (
                                    t_idx,
                                    cstack,
                                    cur_flags,
                                    tuple(sorted(cur_regs.items())),
                                    prune_frame(cur_regs, cur_frame),
                                    iz_mask,
                                )
                            )
                        return

                    if target_val in known_stock_targets:
                        if is_call:
                            after_regs = dict(cur_regs)
                            for cr in (0, 1, 2, 3, 12, 14):
                                after_regs.pop(cr, None)
                            push_seq(idx + 1, None, after_regs, cur_frame)
                        elif cstack:
                            ret_idx, _, _, caller_sp_off, caller_fr = cstack[-1]
                            ret_regs = dict(cur_regs)
                            for cr in (0, 1, 2, 3, 12, 14):
                                ret_regs.pop(cr, None)
                            if caller_sp_off is not None:
                                ret_regs[13] = ("SP", caller_sp_off)
                            else:
                                ret_regs.pop(13, None)
                            wl.append(
                                (
                                    ret_idx,
                                    cstack[:-1],
                                    None,
                                    tuple(sorted(ret_regs.items())),
                                    caller_fr,
                                    iz_mask,
                                )
                            )
                        else:
                            top_return_r0s.add(None)
                        return

                    violations.append(
                        f"{entry_name}:{fn}@0x{a:06x}: unresolvable/unapproved indirect branch target 0x{target_val:08x} ({t})"
                    )
                    return

                violations.append(
                    f"{entry_name}:{fn}@0x{a:06x}: unresolvable indirect branch ({t})"
                )

            # 1. Direct Branch / Branch-with-Link: B<cc> / BL<cc>
            if (w & 0x0E000000) == 0x0A000000:
                is_link = bool(w & 0x01000000)
                imm24 = w & 0xFFFFFF
                if imm24 & 0x800000:
                    imm24 -= 0x1000000
                tgt = (a + 8 + (imm24 << 2)) & 0xFFFFFFFF
                handle_pc_write(tgt, is_link, exec_f_tup, regs, frame)
                continue

            # 2. BX<cc> Rm / BLX<cc> Rm
            if (w & 0x0FFFFFF0) in (0x012FFF10, 0x012FFF30):
                rm = w & 0xF
                tval: object = (a + 8) if rm == 15 else regs.get(rm)
                is_blx = ((w & 0x0FFFFFF0) == 0x012FFF30) or (
                    rm != 14 and regs.get(14) == ((a + 4) & 0xFFFFFFFF)
                )
                handle_pc_write(tval, is_blx, exec_f_tup, regs, frame)
                continue

            # 3. Block Data Transfer: LDM / STM / PUSH / POP
            if (w & 0x0E000000) == 0x08000000:
                p_bit = (w >> 24) & 1
                u_bit = (w >> 23) & 1
                w_bit = (w >> 21) & 1
                l_bit = (w >> 20) & 1
                rn = (w >> 16) & 0xF
                reg_mask = w & 0xFFFF
                rlist = [r for r in range(16) if (reg_mask >> r) & 1]
                cnt = len(rlist)
                if cnt == 0:
                    violations.append(f"{entry_name}:{fn}@0x{a:06x}: invalid empty LDM/STM ({t})")
                    continue
                base_v: object = (a + 8) if rn == 15 else regs.get(rn)
                if u_bit == 1:
                    low_off = 4 if p_bit else 0
                    wb_off = 4 * cnt
                else:
                    low_off = (-4 * cnt) if p_bit else (-4 * cnt + 4)
                    wb_off = -4 * cnt

                if isinstance(base_v, tuple) and base_v[0] == "SP":
                    sp_off = base_v[1]
                    if l_bit == 0:
                        for k, r in enumerate(rlist):
                            val = (a + 8) if r == 15 else regs.get(r)
                            slot = sp_off + low_off + 4 * k
                            if val is not None:
                                frame[slot] = val
                            else:
                                frame.pop(slot, None)
                        if w_bit:
                            regs[rn] = ("SP", sp_off + wb_off)
                        push_seq(idx + 1, exec_f_tup, regs, frame)
                    else:
                        pc_val: object = None
                        for k, r in enumerate(rlist):
                            slot = sp_off + low_off + 4 * k
                            val = frame.get(slot)
                            if r == 15:
                                if (
                                    val is None
                                    and not cstack
                                    and slot >= 0
                                    and entry_name in MID_FUNC_STOCK_FRAME_HOOKS
                                ):
                                    pc_val = "RET_ADDR"
                                else:
                                    pc_val = val
                            else:
                                if val is not None:
                                    regs[r] = val
                                else:
                                    regs.pop(r, None)
                        if w_bit and rn not in rlist:
                            regs[rn] = ("SP", sp_off + wb_off)
                        if 15 in rlist:
                            handle_pc_write(
                                pc_val, False, drop_zregs(exec_f_tup, rlist), regs, frame
                            )
                        else:
                            push_seq(
                                idx + 1,
                                drop_zregs(exec_f_tup, rlist + ([rn] if w_bit else [])),
                                regs,
                                frame,
                            )
                else:
                    if base_v == "PATCH_TAINT":
                        check_mem_span(
                            entry_name, fn, a, "ldm" if l_bit else "stm", "PATCH_TAINT", 4 * cnt, can_write_iz
                        )
                    elif isinstance(base_v, int):
                        check_mem_span(
                            entry_name,
                            fn,
                            a,
                            "ldm" if l_bit else "stm",
                            (base_v + low_off) & 0xFFFFFFFF,
                            4 * cnt,
                            can_write_iz,
                        )
                    if l_bit:
                        for r in rlist:
                            if r != 15:
                                regs.pop(r, None)
                    if w_bit and not (l_bit and rn in rlist):
                        wb_v = addr_offset(base_v, abs(wb_off), wb_off >= 0)
                        if wb_v is not None:
                            regs[rn] = wb_v
                        else:
                            regs.pop(rn, None)
                    if l_bit and 15 in rlist:
                        handle_pc_write(None, False, exec_f_tup, regs, frame)
                    else:
                        mod_r = (rlist if l_bit else []) + ([rn] if w_bit else [])
                        push_seq(idx + 1, drop_zregs(exec_f_tup, mod_r), regs, frame)
                continue

            # 4. Single Data Transfer: LDR / STR / LDRB / STRB
            if (w & 0x0C000000) == 0x04000000:
                i_reg = (w >> 25) & 1
                p_bit = (w >> 24) & 1
                u_bit = (w >> 23) & 1
                b_bit = (w >> 22) & 1
                w_bit = (w >> 21) & 1
                l_bit = (w >> 20) & 1
                rn = (w >> 16) & 0xF
                rd = (w >> 12) & 0xF

                base_v = (a + 8) if rn == 15 else regs.get(rn)
                if i_reg == 0:
                    off_v: object = w & 0xFFF
                else:
                    if w & 0x10:
                        violations.append(
                            f"{entry_name}:{fn}@0x{a:06x}: undefined LDR/STR encoding 0x{w:08x} ({t})"
                        )
                        continue
                    off_v = eval_shifted_rm(
                        w, a, regs, flags.get("CS") if flags else None
                    )
                post_addr = addr_offset(base_v, off_v, bool(u_bit))
                eff = post_addr if p_bit else base_v
                do_wb = (p_bit == 0) or (w_bit == 1)

                # PC-relative literal load
                if (
                    rn == 15
                    and l_bit == 1
                    and b_bit == 0
                    and not do_wb
                    and isinstance(eff, int)
                    and eff in wmap
                ):
                    lw = wmap[eff]
                    checked_lw = lw + 0x04000000 if PATCH_RAM_MIN <= lw < 0x10761000 else lw
                    if is_patch_address(lw) and not iz_start <= checked_lw < iz_end and not (can_write_iz and checked_lw == iz_end):
                        violations.append(
                            f"{entry_name}:{fn}@0x{a:06x}: pre-commit literal outside .bss.init_zero -> {sym_of(lw)}"
                        )
                    elif iz_start <= checked_lw < iz_end and not can_write_iz:
                        violations.append(
                            f"{entry_name}:{fn}@0x{a:06x}: pre-commit PATCH_RAM literal -> {sym_of(lw)}"
                        )
                    if rd == 15:
                        is_call = regs.get(14) == ((a + 4) & 0xFFFFFFFF)
                        handle_pc_write(lw, is_call, exec_f_tup, regs, frame)
                    else:
                        regs[rd] = lw
                        push_seq(idx + 1, drop_zregs(exec_f_tup, [rd]), regs, frame)
                    continue

                # Stack frame load/store
                if isinstance(eff, tuple) and eff[0] == "SP":
                    sp_slot = eff[1]
                    if do_wb and rn != 15 and not (l_bit and rd == rn):
                        if post_addr is not None:
                            regs[rn] = post_addr
                        else:
                            regs.pop(rn, None)
                    if l_bit == 0:
                        sval = (a + 12) if rd == 15 else regs.get(rd)
                        if b_bit == 0 and sval is not None:
                            frame[sp_slot] = sval
                        else:
                            frame.pop(sp_slot, None)
                        push_seq(
                            idx + 1,
                            drop_zregs(exec_f_tup, [rn] if do_wb else []),
                            regs,
                            frame,
                        )
                    else:
                        lval = frame.get(sp_slot) if b_bit == 0 else None
                        if rd == 15:
                            handle_pc_write(lval, False, exec_f_tup, regs, frame)
                        else:
                            if lval is not None:
                                regs[rd] = lval
                            else:
                                regs.pop(rd, None)
                            push_seq(
                                idx + 1,
                                drop_zregs(exec_f_tup, [rd] + ([rn] if do_wb else [])),
                                regs,
                                frame,
                            )
                    continue

                # General memory load/store
                check_mem_span(
                    entry_name,
                    fn,
                    a,
                    "ldr" if l_bit else "str",
                    eff,
                    1 if b_bit else 4,
                    can_write_iz,
                )
                sval_rd = regs.get(rd)
                if do_wb and rn != 15 and not (l_bit and rd == rn):
                    if post_addr is not None:
                        regs[rn] = post_addr
                    else:
                        regs.pop(rn, None)

                next_iz_mask = iz_mask
                if (
                    can_write_iz
                    and l_bit == 0
                    and b_bit == 0
                    and isinstance(eff, int)
                    and iz_start <= eff < iz_end
                    and (eff & 3) == 0
                    and sval_rd == 0
                ):
                    next_iz_mask = iz_mask | (1 << ((eff - iz_start) >> 2))

                if l_bit == 0 and eff == LATCH_ONCE_ADDR:
                    if not can_write_iz:
                        violations.append(
                            f"{entry_name}:{fn}@0x{a:06x}: pre-commit write to 0x{LATCH_ONCE_ADDR:08x} outside init"
                        )
                    elif b_bit == 0 and sval_rd == LATCH_ONCE_MAGIC:
                        if iz_mask != full_iz_mask:
                            violations.append(
                                f"{entry_name}:{fn}@0x{a:06x}: committed 'SNON' before clearing entire .bss.init_zero"
                            )
                        # Masked init committed 'SNON' after clearing .bss.init_zero; no longer pre-commit.
                        continue

                if l_bit == 1:
                    if rd == 15:
                        handle_pc_write(None, False, exec_f_tup, regs, frame)
                        continue
                    if b_bit == 0 and eff in (LATCH_ONCE_ADDR, LATCH_ONCE_ADDR | 0x04000000):
                        regs[rd] = "NON_SNON"
                    else:
                        regs.pop(rd, None)

                mod_mem = ([rd] if l_bit else []) + ([rn] if do_wb else [])
                push_seq(idx + 1, drop_zregs(exec_f_tup, mod_mem), regs, frame, next_iz_mask)
                continue

            # 5. Multiply / Swap / Halfword & Signed Data Transfer (bits [27:25]==000, bit7==1, bit4==1)
            if (w & 0x0E000090) == 0x00000090:
                sh_bits = (w >> 5) & 3
                if sh_bits == 0:
                    # MUL / MLA / UMULL / UMLAL / SMULL / SMLAL / SWP / SWPB
                    if (w & 0x0FB00FF0) == 0x01000090:
                        b_bit = (w >> 22) & 1
                        rn = (w >> 16) & 0xF
                        rd = (w >> 12) & 0xF
                        eff = regs.get(rn)
                        check_mem_span(entry_name, fn, a, "swp", eff, 1 if b_bit else 4, can_write_iz)
                        if rd == 15:
                            handle_pc_write(None, False, exec_f_tup, regs, frame)
                            continue
                        regs.pop(rd, None)
                        push_seq(idx + 1, drop_zregs(exec_f_tup, [rd]), regs, frame)
                        continue
                    if (w & 0x0FC000F0) == 0x00000090:
                        s_bit = (w >> 20) & 1
                        rd_mul = (w >> 16) & 0xF
                        if rd_mul == 15:
                            handle_pc_write(None, False, exec_f_tup, regs, frame)
                            continue
                        regs.pop(rd_mul, None)
                        push_seq(
                            idx + 1,
                            (("ZREG", rd_mul),) if s_bit else drop_zregs(exec_f_tup, [rd_mul]),
                            regs,
                            frame,
                        )
                        continue
                    if (w & 0x0F8000F0) == 0x00800090:
                        s_bit = (w >> 20) & 1
                        rd_hi = (w >> 16) & 0xF
                        rd_lo = (w >> 12) & 0xF
                        if 15 in (rd_hi, rd_lo):
                            handle_pc_write(None, False, exec_f_tup, regs, frame)
                            continue
                        regs.pop(rd_hi, None)
                        regs.pop(rd_lo, None)
                        push_seq(
                            idx + 1,
                            None if s_bit else drop_zregs(exec_f_tup, [rd_hi, rd_lo]),
                            regs,
                            frame,
                        )
                        continue
                    violations.append(
                        f"{entry_name}:{fn}@0x{a:06x}: unhandled multiply/ext opcode 0x{w:08x} ({t})"
                    )
                    continue

                # Halfword / Signed Byte / LDRD / STRD
                p_bit = (w >> 24) & 1
                u_bit = (w >> 23) & 1
                i_imm = (w >> 22) & 1
                w_bit = (w >> 21) & 1
                l_bit = (w >> 20) & 1
                rn = (w >> 16) & 0xF
                rd = (w >> 12) & 0xF
                base_v = (a + 8) if rn == 15 else regs.get(rn)
                off_v = (
                    (((w >> 4) & 0xF0) | (w & 0xF))
                    if i_imm
                    else ((a + 8) if (w & 0xF) == 15 else regs.get(w & 0xF))
                )
                post_addr = addr_offset(base_v, off_v, bool(u_bit))
                eff = post_addr if p_bit else base_v
                do_wb = (p_bit == 0) or (w_bit == 1)

                is_double = (l_bit == 0) and (sh_bits in (2, 3))
                is_load = (l_bit == 1) or (l_bit == 0 and sh_bits == 2)
                nbytes = 8 if is_double else (1 if sh_bits == 2 else 2)

                if isinstance(eff, tuple) and eff[0] == "SP":
                    frame.pop(eff[1], None)
                    if is_double:
                        frame.pop(eff[1] + 4, None)
                else:
                    check_mem_span(
                        entry_name, fn, a, "ldr" if is_load else "str", eff, nbytes, can_write_iz
                    )
                    if not is_load and eff == LATCH_ONCE_ADDR and not can_write_iz:
                        violations.append(
                            f"{entry_name}:{fn}@0x{a:06x}: pre-commit write to 0x{LATCH_ONCE_ADDR:08x} outside init"
                        )

                if do_wb and rn != 15 and not (is_load and rd == rn):
                    if post_addr is not None:
                        regs[rn] = post_addr
                    else:
                        regs.pop(rn, None)

                if is_load:
                    if rd == 15 or (is_double and (rd + 1) == 15):
                        handle_pc_write(None, False, exec_f_tup, regs, frame)
                        continue
                    regs.pop(rd, None)
                    if is_double:
                        regs.pop(rd + 1, None)

                mod_hw = ([rd, rd + 1] if (is_load and is_double) else ([rd] if is_load else [])) + (
                    [rn] if do_wb else []
                )
                push_seq(idx + 1, drop_zregs(exec_f_tup, mod_hw), regs, frame)
                continue

            # 6. MRS / MSR / misc system space (bits [27:26]==00, I==0/1, opc in 8..11, S==0)
            if (w & 0x0F900000) == 0x01000000 or (w & 0x0F900000) == 0x03000000:
                if (w & 0x0FBF0FFF) == 0x010F0000:  # MRS Rd, CPSR/SPSR
                    rd = (w >> 12) & 0xF
                    if rd == 15:
                        handle_pc_write(None, False, exec_f_tup, regs, frame)
                        continue
                    regs.pop(rd, None)
                    push_seq(idx + 1, drop_zregs(exec_f_tup, [rd]), regs, frame)
                    continue
                if (w & 0x0FB0FFF0) == 0x0120F000 or (w & 0x0FB0F000) == 0x0320F000:  # MSR
                    field_mask = (w >> 16) & 0xF
                    next_fl = None if (field_mask & 0x8) else exec_f_tup
                    push_seq(idx + 1, next_fl, regs, frame)
                    continue
                violations.append(
                    f"{entry_name}:{fn}@0x{a:06x}: unhandled misc/indirect instruction 0x{w:08x} ({t})"
                )
                continue

            # 7. Data Processing: AND..MVN
            if (w & 0x0C000000) == 0x00000000:
                i_imm = (w >> 25) & 1
                opc = (w >> 21) & 0xF
                s_bit = (w >> 20) & 1
                rn = (w >> 16) & 0xF
                rd = (w >> 12) & 0xF
                reg_shift = (i_imm == 0) and bool(w & 0x10)
                op1: object = ((a + 12) if reg_shift else (a + 8)) if rn == 15 else regs.get(rn)
                carry_prev = flags.get("CS") if flags else None
                if i_imm:
                    imm8 = w & 0xFF
                    rot = ((w >> 8) & 0xF) * 2
                    op2: object = (
                        imm8 if rot == 0 else (((imm8 >> rot) | (imm8 << (32 - rot))) & 0xFFFFFFFF)
                    )
                else:
                    op2 = eval_shifted_rm(w, a, regs, carry_prev)

                # Test-only opcodes: TST(8), TEQ(9), CMP(10), CMN(11)
                if opc == 10:  # CMP
                    if fn == "ui_is_up" and (
                        (op1 == "NON_SNON" and op2 == LATCH_ONCE_MAGIC)
                        or (op2 == "NON_SNON" and op1 == LATCH_ONCE_MAGIC)
                    ):
                        saw_ui_latch_gate = True
                    cfl = make_sub_flags(op1, op2)
                    if cfl is None and op1 is None and op2 == 0 and rn != 15:
                        cfl = (("ZREG", rn),)
                    push_seq(idx + 1, cfl, regs, frame)
                    continue
                if opc == 11:  # CMN
                    push_seq(idx + 1, make_add_flags(op1, op2), regs, frame)
                    continue
                if opc == 8:  # TST
                    if op1 == 0 or op2 == 0:
                        tres: object = 0
                    elif isinstance(op1, int) and isinstance(op2, int):
                        tres = (op1 & op2) & 0xFFFFFFFF
                    else:
                        tres = None
                    tfl = make_logic_flags(tres, carry_prev)
                    if (
                        tfl is None
                        and op1 is None
                        and not i_imm
                        and (w & 0xFF0) == 0
                        and (w & 0xF) == rn
                        and rn != 15
                    ):
                        tfl = (("ZREG", rn),)
                    push_seq(idx + 1, tfl, regs, frame)
                    continue
                if opc == 9:  # TEQ
                    if (op1 == "NON_SNON" and op2 == LATCH_ONCE_MAGIC) or (
                        op2 == "NON_SNON" and op1 == LATCH_ONCE_MAGIC
                    ):
                        push_seq(idx + 1, (("Z", False),), regs, frame)
                        continue
                    tres = ((op1 ^ op2) & 0xFFFFFFFF) if (isinstance(op1, int) and isinstance(op2, int)) else None
                    tfl = make_logic_flags(tres, carry_prev)
                    if tfl is None and op1 is None and op2 == 0 and rn != 15:
                        tfl = (("ZREG", rn),)
                    push_seq(idx + 1, tfl, regs, frame)
                    continue

                res: object = None
                next_fl: tuple[tuple[str, bool], ...] | None = exec_f_tup
                if opc == 0:  # AND
                    if op1 == 0 or op2 == 0:
                        res = 0
                    elif isinstance(op1, int) and isinstance(op2, int):
                        res = (op1 & op2) & 0xFFFFFFFF
                    elif is_patch_ram(op1) or is_patch_ram(op2):
                        res = "PATCH_TAINT"
                    if s_bit:
                        next_fl = make_logic_flags(res, carry_prev)
                elif opc == 1:  # EOR
                    if isinstance(op1, int) and isinstance(op2, int):
                        res = (op1 ^ op2) & 0xFFFFFFFF
                    elif op2 == 0:
                        res = op1
                    elif op1 == 0:
                        res = op2
                    elif is_patch_ram(op1) or is_patch_ram(op2):
                        res = "PATCH_TAINT"
                    if s_bit:
                        next_fl = make_logic_flags(res, carry_prev)
                elif opc == 2:  # SUB
                    res = addr_offset(op1, op2, False)
                    if s_bit:
                        next_fl = make_sub_flags(op1, op2)
                elif opc == 3:  # RSB
                    res = addr_offset(op2, op1, False)
                    if s_bit:
                        next_fl = make_sub_flags(op2, op1)
                elif opc == 4:  # ADD
                    if isinstance(op2, tuple) and op2[0] == "SP" and isinstance(op1, int):
                        res = addr_offset(op2, op1, True)
                    else:
                        res = addr_offset(op1, op2, True)
                    if s_bit:
                        next_fl = make_add_flags(op1, op2)
                elif opc == 5:  # ADC
                    if isinstance(op1, int) and isinstance(op2, int) and carry_prev is not None:
                        res = (op1 + op2 + (1 if carry_prev else 0)) & 0xFFFFFFFF
                    elif is_patch_ram(op1) or is_patch_ram(op2):
                        res = "PATCH_TAINT"
                    if s_bit:
                        next_fl = make_logic_flags(res)
                elif opc == 6:  # SBC
                    if isinstance(op1, int) and isinstance(op2, int) and carry_prev is not None:
                        res = (op1 - op2 - (0 if carry_prev else 1)) & 0xFFFFFFFF
                    elif is_patch_ram(op1):
                        res = "PATCH_TAINT"
                    if s_bit:
                        next_fl = make_logic_flags(res)
                elif opc == 7:  # RSC
                    if isinstance(op1, int) and isinstance(op2, int) and carry_prev is not None:
                        res = (op2 - op1 - (0 if carry_prev else 1)) & 0xFFFFFFFF
                    elif is_patch_ram(op2):
                        res = "PATCH_TAINT"
                    if s_bit:
                        next_fl = make_logic_flags(res)
                elif opc == 12:  # ORR
                    if op1 == 0:
                        res = op2
                    elif op2 == 0:
                        res = op1
                    elif isinstance(op1, int) and isinstance(op2, int):
                        res = (op1 | op2) & 0xFFFFFFFF
                    elif is_patch_ram(op1) or is_patch_ram(op2):
                        res = "PATCH_TAINT"
                    if s_bit:
                        next_fl = make_logic_flags(res, carry_prev)
                elif opc == 13:  # MOV
                    res = op2
                    if s_bit:
                        next_fl = make_logic_flags(res, carry_prev)
                elif opc == 14:  # BIC
                    if op1 == 0 or op2 == 0xFFFFFFFF:
                        res = 0
                    elif op2 == 0:
                        res = op1
                    elif isinstance(op1, int) and isinstance(op2, int):
                        res = (op1 & (~op2 & 0xFFFFFFFF)) & 0xFFFFFFFF
                    elif is_patch_ram(op1):
                        res = "PATCH_TAINT"
                    if s_bit:
                        next_fl = make_logic_flags(res, carry_prev)
                elif opc == 15:  # MVN
                    if isinstance(op2, int):
                        res = (~op2) & 0xFFFFFFFF
                    if s_bit:
                        next_fl = make_logic_flags(res, carry_prev)

                if rd == 15:
                    is_call = (res != "RET_ADDR") and (regs.get(14) == ((a + 4) & 0xFFFFFFFF))
                    handle_pc_write(res, is_call, next_fl if not s_bit else None, regs, frame)
                else:
                    if res is not None:
                        regs[rd] = res
                    else:
                        regs.pop(rd, None)
                    if s_bit and next_fl is None and res is None:
                        next_fl = (("ZREG", rd),)
                    elif not s_bit:
                        next_fl = drop_zregs(next_fl, [rd])
                    push_seq(idx + 1, next_fl, regs, frame)
                continue

            # 8. Any other instruction class (coprocessor / SWI / undefined) on pre-commit path -> FAIL
            violations.append(
                f"{entry_name}:{fn}@0x{a:06x}: unsupported pre-commit instruction 0x{w:08x} ({t})"
            )

        return top_return_r0s

    if "ui_is_up" in byname:
        ui_rets = analyze_entry("ui_is_up", allow_init_zero_writes=False)
        if not saw_ui_latch_gate:
            raise SystemExit(
                f"ERROR: ui_is_up in {elf_path} does not gate on 0x{LATCH_ONCE_ADDR:08x} == 'SNON'"
            )
        if not ui_rets or any(r != 0 for r in ui_rets):
            violations.append(
                f"ui_is_up: pre-commit return value not provably 0 (got {sorted(map(str, ui_rets))})"
            )

    if "xfade_is_active" in byname:
        xf_rets = analyze_entry("xfade_is_active", allow_init_zero_writes=False)
        if not xf_rets or any(r != 0 for r in xf_rets):
            violations.append(
                f"xfade_is_active: pre-commit return value not provably 0 (got {sorted(map(str, xf_rets))})"
            )

    hooks = {x[2] for x in apply_patch.COMMON_BL_HOOKS if x[2] in byname}
    for d in (apply_patch.BL_HOOKS, apply_patch.B_HOOKS, apply_patch.PTR_HOOKS):
        for items in d.values():
            for x in items:
                if x[2] in byname:
                    hooks.add(x[2])
    if "hook_vrec_menulist_paint" in byname:
        hooks.add("hook_vrec_menulist_paint")
    for gname in global_text_syms:
        if gname in byname and gname != "ui_is_up":
            hooks.add(gname)

    for h in sorted(hooks):
        analyze_entry(h, allow_init_zero_writes=(h in ("hook_ui_dispatch_ev", "hook_lcd_blit")))

    if violations:
        uniq = list(dict.fromkeys(violations))
        detail = "\n  ".join(uniq[:20])
        raise SystemExit(
            f"ERROR: pre-commit NOLOAD / PATCH_RAM / CFG check failed in {elf_path} "
            f"({len(uniq)} violations):\n  {detail}"
        )


UI_READY_500_ADDR = 0x1081E128
UI_READY_500_WORD = 500
XFADE_HOOK_ENTRIES = (
    "hook_native_gapless_count",
    "hook_xfade_natural_next",
    "hook_pcmq_init",
    "hook_pcmq_set_slots",
    "hook_xfade_dma_reclaim",
    "hook_xfade_audio_eof",
    "hook_xfade_cross_codec",
    "hook_xfade_set_chunk",
    "hook_xfade_acquire_slot",
    "hook_xfade_pcm",
    "hook_xfade_submit_dma",
    "hook_xfade_advance",
)


def check_elf_post_ui_xfade_abort(elf_path: Path, is_release: bool, *, settings_trace: bool = False) -> None:
    """Whole-image interprocedural ARMv4T CFG verifier for post-UI aborted-crossfade state.

    Models a boot where UI-up committed (*0x1081db30 == 'SNON', *0x1081e128 == 500) and
    crossfade init aborted (g_boot_latch.{latched=0, reinit_blocked=1, xfade_disabled=1,
    bss_cleared=0, xfade_init_state=3}), leaving .bss.xfade_init_zero uninitialized:
      1. Zero COP_CTL (0x60007000..7fff) or STOCK_COP_AUDIO_STATE_ADDR (0x1493c800..ff) literals.
      2. ui_is_up provably returns {1} (non-crossfade Snappy features stay active).
      3. xfade_bss_ready / xfade_boot_enabled / xfade_is_active provably return {0}.
      4. hook_ui_dispatch_ev, all 10 crossfade hooks, and every function referencing crossfade
         NOLOAD symbols perform ZERO loads or stores into .bss.xfade_init_zero / g_xfade_trk /
         g_xfade_alb and never re-enter xfade_try_init_post_dispatch.
    """
    _ = is_release
    nm_bin = shutil.which("arm-none-eabi-nm")
    objdump_bin = shutil.which("arm-none-eabi-objdump")
    if not nm_bin or not objdump_bin:
        raise SystemExit("ERROR: arm-none-eabi-nm / arm-none-eabi-objdump not found in PATH")

    nm_out = subprocess.check_output([nm_bin, "-n", "-S", str(elf_path)], text=True)
    syms: dict[str, int] = {}
    bss_syms: list[tuple[int, int, str]] = []
    for ln in nm_out.splitlines():
        parts = ln.split()
        if len(parts) < 3:
            continue
        addr = int(parts[0], 16)
        name = parts[-1]
        syms[name] = addr
        if len(parts) == 4 and is_patch_address(addr):
            bss_syms.append((addr, addr + int(parts[1], 16), name))

    for req in ("__patch_xfade_zero_start", "__patch_xfade_zero_end", "g_boot_latch"):
        if req not in syms:
            raise SystemExit(f"ERROR: missing symbol {req} in {elf_path}")

    xf_start = syms["__patch_xfade_zero_start"]
    xf_end = syms["__patch_xfade_zero_end"]
    if xf_end <= xf_start:
        raise SystemExit(f"ERROR: empty .bss.xfade_init_zero in {elf_path}")

    forbidden_spans: list[tuple[int, int]] = [(xf_start, xf_end)]
    for s, e, n in bss_syms:
        if n in ("g_xfade_trk", "g_xfade_alb"):
            forbidden_spans.append((s, e))

    def in_xfade_noload(addr: int) -> bool:
        return any(patch_physical(s) <= patch_physical(addr) < patch_physical(e) for s, e in forbidden_spans)

    def is_xfade_taint(v: object) -> bool:
        return v == "XFADE_TAINT" or (isinstance(v, int) and in_xfade_noload(v))

    def sym_of(addr: int) -> str:
        for s, e, n in bss_syms:
            if s <= addr < e:
                return f"{n}@0x{addr:08x}"
        return f"0x{addr:08x}"

    def s32(v: int) -> int:
        return v - 0x100000000 if (v & 0x80000000) else v

    latch_base = syms["g_boot_latch"]
    const_words: dict[int, int] = {
        LATCH_ONCE_ADDR: LATCH_ONCE_MAGIC,
        UI_READY_500_ADDR: UI_READY_500_WORD,
        LATCH_ONCE_ADDR | 0x04000000: LATCH_ONCE_MAGIC,
        UI_READY_500_ADDR | 0x04000000: UI_READY_500_WORD,
        latch_base + 0: 0,
        latch_base + 4: 0,
    }
    const_bytes: dict[int, int] = {
        latch_base + 8: 0,   # latched
        latch_base + 9: 1,   # reinit_blocked
        latch_base + 11: 1,  # xfade_disabled
        latch_base + 12: 0,  # bss_cleared
        latch_base + 13: 3,  # xfade_init_state = FAILSAFE_XFADE_INIT_ABORTED
    }

    dis = subprocess.check_output(
        [objdump_bin, "-d", "-z", "-m", "armv4t", str(elf_path)], text=True
    )
    insns: list[tuple[int, int, str, str]] = []
    addr_to_idx: dict[int, int] = {}
    wmap: dict[int, int] = {}
    byname: dict[str, int] = {}
    fns_with_xfade_lits: set[str] = set()
    cur_fname: str | None = None
    for ln in dis.splitlines():
        m_fn = re.match(r"^([0-9a-f]{8}) <([^>]+)>:$", ln)
        if m_fn:
            cur_fname = m_fn.group(2)
            byname[cur_fname] = int(m_fn.group(1), 16)
            continue
        m_ins = re.match(r"^\s*([0-9a-f]+):\s+([0-9a-f]{8})\s+(.*)$", ln)
        if m_ins and cur_fname is not None:
            a, w, t = int(m_ins.group(1), 16), int(m_ins.group(2), 16), m_ins.group(3).strip()
            if (w & 0xFFFFF000) == 0x60007000 or (w & 0xFFFFFF00) == 0x1493C800:
                raise SystemExit(
                    f"ERROR: forbidden COP register/state literal 0x{w:08x} in {elf_path} "
                    f"({cur_fname}@0x{a:06x})"
                )
            if in_xfade_noload(w):
                fns_with_xfade_lits.add(cur_fname)
            addr_to_idx[a] = len(insns)
            wmap[a] = w
            insns.append((a, w, t, cur_fname))

    known_stock_targets = set(collect_known_stock_targets())
    forbidden_fs_addrs = {
        0x00122A0C,
        0x000A449C,
        0x000A4424,
        0x000A4504,
        0x000A4400,
        0x000DB050,
        0x000A4D84,
        0x000BFE50,
        0x000DB090,
        0x00093EA0,
    }
    for src_rel in ("patch/snappy.c", "patch/snappy_browse.h"):
        src_path = REPO_ROOT / src_rel
        if not src_path.is_file():
            continue
        src_txt = src_path.read_text(encoding="utf-8")
        for pat in (
            r"\(\s*(?:void|int|uint\d+_t)\s*\*?\s*\(\*\)\s*\([^)]*\)\s*\)\s*(0x[0-9a-fA-F]+)u?",
            r"\(fn_[a-z0-9_]+_t\)\s*(0x[0-9a-fA-F]+)u?",
            r"ldr[a-z]*\s+(?:pc|ip),\s*=(0x[0-9a-fA-F]+)",
        ):
            for m in re.finditer(pat, src_txt):
                tgt_a = int(m.group(1), 16)
                if 0 < tgt_a < STOCK_OSOS_LEN and (tgt_a & 3) == 0 and tgt_a not in forbidden_fs_addrs:
                    known_stock_targets.add(tgt_a)
    violations: list[str] = []

    def eval_cond(cc: int, flags: dict[str, int | bool] | None) -> bool | None:
        if cc == 0xE:
            return True
        if cc == 0xF:
            return False
        if not flags:
            return None
        v = flags.get(ARM_COND_PRED_KEYS[cc >> 1])
        if not isinstance(v, bool):
            return None
        return v if (cc & 1) == 0 else (not v)

    def refine_flags(
        flags: dict[str, int | bool] | None,
        cc: int,
        holds: bool,
        regs_to_refine: dict[int, object] | None = None,
    ) -> tuple[tuple[str, int | bool], ...]:
        nf: dict[str, int | bool] = dict(flags) if flags else {}
        pkey = ARM_COND_PRED_KEYS[cc >> 1]
        pval = holds if (cc & 1) == 0 else (not holds)
        nf[pkey] = pval
        if pkey == "Z" and pval:
            nf["HI"] = False
            nf["GT"] = False
            zreg = nf.get("ZREG")
            if regs_to_refine is not None and isinstance(zreg, int):
                regs_to_refine[zreg] = 0
        return tuple(sorted(nf.items()))

    def drop_zregs(
        fl_tup: tuple[tuple[str, int | bool], ...] | None, modified: list[int]
    ) -> tuple[tuple[str, int | bool], ...] | None:
        if not fl_tup:
            return fl_tup
        for k, v in fl_tup:
            if k == "ZREG" and isinstance(v, int) and v in modified:
                return tuple((kk, vv) for kk, vv in fl_tup if kk != "ZREG") or None
        return fl_tup

    def make_sub_flags(v1: object, v2: object) -> tuple[tuple[str, bool], ...] | None:
        if isinstance(v1, int) and isinstance(v2, int):
            a32 = v1 & 0xFFFFFFFF
            b32 = v2 & 0xFFFFFFFF
            res = (a32 - b32) & 0xFFFFFFFF
            sa, sb, sr = s32(a32), s32(b32), s32(res)
            ovf = (sa >= 0 and sb < 0 and sr < 0) or (sa < 0 and sb >= 0 and sr >= 0)
            return (
                ("CS", a32 >= b32),
                ("GE", sa >= sb),
                ("GT", sa > sb),
                ("HI", a32 > b32),
                ("MI", bool(res & 0x80000000)),
                ("VS", ovf),
                ("Z", a32 == b32),
            )
        return None

    def make_add_flags(v1: object, v2: object) -> tuple[tuple[str, bool], ...] | None:
        if isinstance(v1, int) and isinstance(v2, int):
            a32 = v1 & 0xFFFFFFFF
            b32 = v2 & 0xFFFFFFFF
            full = a32 + b32
            res = full & 0xFFFFFFFF
            sa, sb, sr = s32(a32), s32(b32), s32(res)
            ovf = (sa >= 0 and sb >= 0 and sr < 0) or (sa < 0 and sb < 0 and sr >= 0)
            cs = full > 0xFFFFFFFF
            ge = (res >= 0x80000000) == ovf
            return (
                ("CS", cs),
                ("GE", ge),
                ("GT", ge and res != 0),
                ("HI", cs and res != 0),
                ("MI", bool(res & 0x80000000)),
                ("VS", ovf),
                ("Z", res == 0),
            )
        return None

    def make_logic_flags(
        res: object, carry_prev: bool | None = None
    ) -> tuple[tuple[str, bool], ...] | None:
        if isinstance(res, int):
            r32 = res & 0xFFFFFFFF
            out: dict[str, bool] = {"Z": r32 == 0, "MI": bool(r32 & 0x80000000)}
            if isinstance(carry_prev, bool):
                out["CS"] = carry_prev
                out["HI"] = carry_prev and (r32 != 0)
            return tuple(sorted(out.items()))
        return None

    def eval_shifted_rm(w: int, pc_a: int, regs: dict[int, object], carry_in: object) -> object:
        rm = w & 0xF
        by_reg = bool(w & 0x10)
        stype = (w >> 5) & 3
        vm: object = ((pc_a + 12) if by_reg else (pc_a + 8)) if rm == 15 else regs.get(rm)
        if not by_reg:
            sh: int | None = (w >> 7) & 0x1F
            if sh == 0 and stype == 0:
                return vm
        else:
            rs = (w >> 8) & 0xF
            vs: object = (pc_a + 8) if rs == 15 else regs.get(rs)
            if is_xfade_taint(vs):
                return "XFADE_TAINT"
            sh = (vs & 0xFF) if isinstance(vs, int) else None
        if sh is None or not isinstance(vm, int):
            return "XFADE_TAINT" if is_xfade_taint(vm) else None
        vm &= 0xFFFFFFFF
        if stype == 0:
            return 0 if sh >= 32 else ((vm << sh) & 0xFFFFFFFF)
        if stype == 1:
            return 0 if ((not by_reg and sh == 0) or sh >= 32) else ((vm >> sh) & 0xFFFFFFFF)
        if stype == 2:
            if (not by_reg and sh == 0) or sh >= 32:
                return 0xFFFFFFFF if (vm & 0x80000000) else 0
            return (s32(vm) >> sh) & 0xFFFFFFFF
        if not by_reg and sh == 0:
            if not isinstance(carry_in, bool):
                return None
            return (((1 if carry_in else 0) << 31) | (vm >> 1)) & 0xFFFFFFFF
        r = sh & 31
        return vm if r == 0 else (((vm >> r) | (vm << (32 - r))) & 0xFFFFFFFF)

    def addr_offset(base_v: object, off_v: object, add_up: bool) -> object:
        if isinstance(base_v, tuple) and base_v[0] == "SP" and isinstance(off_v, int):
            noff = base_v[1] + (off_v if add_up else -off_v)
            return ("SP", noff) if -4096 <= noff <= 256 else None
        if isinstance(base_v, int) and isinstance(off_v, int):
            return (base_v + (off_v if add_up else -off_v)) & 0xFFFFFFFF
        if is_xfade_taint(base_v) or (add_up and is_xfade_taint(off_v)):
            return "XFADE_TAINT"
        return None

    def prune_frame(regs: dict[int, object], frame: dict[int, object]) -> tuple[tuple[int, object], ...]:
        sp_v = regs.get(13)
        if not (isinstance(sp_v, tuple) and sp_v[0] == "SP"):
            return ()
        min_off = sp_v[1]
        return tuple(sorted((k, v) for k, v in frame.items() if k >= min_off and v is not None))

    def check_xfade_span(entry_name: str, fn: str, pc_a: int, rw: str, eff: object, nbytes: int) -> None:
        if eff == "XFADE_TAINT":
            violations.append(
                f"{entry_name}:{fn}@0x{pc_a:06x}: post-UI xfade-abort {rw} via tainted xfade NOLOAD pointer"
            )
            return
        if not isinstance(eff, int):
            return
        for delta in range(0, max(nbytes, 1)):
            ea = (eff + delta) & 0xFFFFFFFF
            if in_xfade_noload(ea):
                violations.append(
                    f"{entry_name}:{fn}@0x{pc_a:06x}: post-UI xfade-abort {rw} uninitialized xfade NOLOAD -> {sym_of(ea)}"
                )
                return

    # Read immutable ELF sections, including byte strings omitted by -d's
    # instruction-word parser. Treating these bytes as unknown invents arbitrary
    # needle lengths in radio_has_sub_ci and multiplies dispatch paths.
    rom_bytes = {}
    elf_data = elf_path.read_bytes()
    shoff = struct.unpack_from("<I", elf_data, 32)[0]
    shsize, shcount = struct.unpack_from("<HH", elf_data, 46)
    for si in range(shcount):
        _, typ, fl, va, off, size = struct.unpack_from("<6I", elf_data, shoff + si * shsize)
        if typ == 1 and fl & 2 and not fl & 1:
            rom_bytes.update(enumerate(elf_data[off:off + size], va))
    const_bytes.update(rom_bytes)
    for va in rom_bytes:
        if va % 4 == 0 and all(va + j in rom_bytes for j in range(4)):
            const_words[va] = sum(rom_bytes[va + j] << (8 * j) for j in range(4))

    def analyze_abort_entry(entry_name: str, strict_indirect: bool) -> set[object]:
        if entry_name not in byname:
            return set()
        start_idx = addr_to_idx[byname[entry_name]]
        init_regs: tuple[tuple[int, object], ...] = ((13, ("SP", 0)), (14, "RET_ADDR"))
        wl: list[
            tuple[
                int,
                tuple[tuple[int, int, str, int | None, tuple[tuple[int, object], ...]], ...],
                tuple[tuple[str, int | bool], ...] | None,
                tuple[tuple[int, object], ...],
                tuple[tuple[int, object], ...],
            ]
        ] = [(start_idx, (), None, init_regs, ())]
        seen: set[tuple[object, ...]] = set()
        joined = {}
        reg_val_seen: dict[tuple[int, tuple[int, ...], int], set[object]] = {}
        top_return_r0s: set[object] = set()

        steps = 0
        while wl:
            steps += 1
            check_cfg_budget(entry_name, steps, len(seen), len(wl),
                             insns[wl[-1][0]][3] if 0 <= wl[-1][0] < len(insns) else "out of bounds")
            if len(violations) >= 64:
                break
            idx, cstack, f_tup, r_tup, fr_tup = wl.pop()
            if idx < 0 or idx >= len(insns):
                violations.append(f"{entry_name}: control flow fell out of bounds (idx={idx})")
                continue

            fn_at_idx = insns[idx][3]
            if fn_at_idx == "xfade_try_init_post_dispatch":
                violations.append(
                    f"{entry_name}: re-entered xfade_try_init_post_dispatch after xfade abort"
                )
                continue

            # Join converging paths within the same predicate/call context.
            # Unknown values subsume ordinary constants; xfade pointers retain
            # explicit taint so a join cannot hide a forbidden access.
            def join_values(old, new):
                od, nd = dict(old), dict(new)
                out = {}
                for key in od.keys() | nd.keys():
                    ov, nv = od.get(key), nd.get(key)
                    if ov == nv and ov is not None:
                        out[key] = ov
                    elif is_xfade_taint(ov) or is_xfade_taint(nv):
                        out[key] = "XFADE_TAINT"
                return tuple(sorted(out.items()))

            # Keep the small publication predicates exact: cached and
            # uncached latch aliases are correlated with their CPU branch.
            exact = r_tup if fn_at_idx in {
                "ui_is_up", "xfade_bss_ready", "xfade_boot_enabled", "xfade_is_active"
            } else None
            context = (idx, tuple(ce[:4] for ce in cstack), f_tup, exact)
            incoming = (r_tup, fr_tup, tuple(ce[4] for ce in cstack))
            if context in joined:
                old = joined[context]
                incoming = (join_values(old[0], r_tup), join_values(old[1], fr_tup),
                            tuple(join_values(o, n) for o, n in zip(old[2], incoming[2])))
                if incoming == old:
                    continue
            joined[context] = incoming
            r_tup, fr_tup, caller_frames = incoming
            cstack = tuple(ce[:4] + (fr,) for ce, fr in zip(cstack, caller_frames))
            cstack_pcs = tuple(ce[0] for ce in cstack)
            regs = dict(r_tup)
            widened = False
            for rk, rv in list(regs.items()):
                if rk == 13:
                    continue
                s = reg_val_seen.setdefault((idx, cstack_pcs, rk), set())
                if len(s) >= 16 and rv not in s:
                    if is_xfade_taint(rv):
                        regs[rk] = "XFADE_TAINT"
                    else:
                        regs.pop(rk, None)
                    widened = True
                else:
                    s.add(rv)
            if widened:
                r_tup = tuple(sorted(regs.items()))

            st_key = (idx, cstack, f_tup, r_tup, fr_tup)
            if st_key in seen:
                continue
            seen.add(st_key)

            a, w, t, fn = insns[idx]
            if w == 0 or t.startswith(".word"):
                violations.append(f"{entry_name}:{fn}@0x{a:06x}: executed data/padding word ({t})")
                continue

            flags = dict(f_tup) if f_tup else None
            cc = (w >> 28) & 0xF
            if cc == 0xF:
                violations.append(f"{entry_name}:{fn}@0x{a:06x}: unsupported ext opcode 0x{w:08x}")
                continue

            ce = eval_cond(cc, flags)
            if ce is False:
                wl.append((idx + 1, cstack, f_tup, r_tup, fr_tup))
                continue

            exec_f_tup = f_tup
            if ce is None:
                skip_regs = dict(regs)
                skip_f_tup = refine_flags(flags, cc, False, skip_regs)
                wl.append((idx + 1, cstack, skip_f_tup, tuple(sorted(skip_regs.items())), fr_tup))
                exec_f_tup = refine_flags(flags, cc, True, regs)
                flags = dict(exec_f_tup)

            frame = dict(fr_tup)

            def push_seq(
                next_idx: int,
                next_flags: tuple[tuple[str, int | bool], ...] | None,
                next_regs: dict[int, object],
                next_frame: dict[int, object],
            ) -> None:
                wl.append(
                    (
                        next_idx,
                        cstack,
                        next_flags,
                        tuple(sorted(next_regs.items())),
                        prune_frame(next_regs, next_frame),
                    )
                )

            def finish_external_call_or_tail(
                is_call: bool,
                cur_regs: dict[int, object],
                cur_frame: dict[int, object],
            ) -> None:
                if is_call:
                    after_regs = dict(cur_regs)
                    for cr in (0, 1, 2, 3, 12, 14):
                        after_regs.pop(cr, None)
                    push_seq(idx + 1, None, after_regs, cur_frame)
                elif cstack:
                    ret_idx, _, _, caller_sp_off, caller_fr = cstack[-1]
                    ret_regs = dict(cur_regs)
                    for cr in (0, 1, 2, 3, 12, 14):
                        ret_regs.pop(cr, None)
                    if caller_sp_off is not None:
                        ret_regs[13] = ("SP", caller_sp_off)
                    else:
                        ret_regs.pop(13, None)
                    wl.append((ret_idx, cstack[:-1], None, tuple(sorted(ret_regs.items())), caller_fr))
                else:
                    top_return_r0s.add(None)

            def handle_pc_write(
                target_val: object,
                is_call: bool,
                cur_flags: tuple[tuple[str, int | bool], ...] | None,
                cur_regs: dict[int, object],
                cur_frame: dict[int, object],
            ) -> None:
                if target_val == "RET_ADDR" and not is_call:
                    if cstack:
                        ret_idx, _, _, caller_sp_off, caller_fr = cstack[-1]
                        ret_regs = dict(cur_regs)
                        ret_regs.pop(14, None)
                        if caller_sp_off is not None:
                            ret_regs[13] = ("SP", caller_sp_off)
                        else:
                            ret_regs.pop(13, None)
                        wl.append((ret_idx, cstack[:-1], cur_flags, tuple(sorted(ret_regs.items())), caller_fr))
                    else:
                        top_return_r0s.add(cur_regs.get(0))
                    return

                if isinstance(target_val, int):
                    if (target_val & 3) != 0:
                        violations.append(
                            f"{entry_name}:{fn}@0x{a:06x}: misaligned branch target 0x{target_val:08x}"
                        )
                        return
                    if target_val in addr_to_idx:
                        t_idx = addr_to_idx[target_val]
                        if is_call:
                            if any(ce_i == t_idx or ret_i == idx + 1 for ret_i, ce_i, _, _, _ in cstack):
                                finish_external_call_or_tail(True, cur_regs, cur_frame)
                                return
                            sp_v = cur_regs.get(13)
                            cur_sp_off = (
                                sp_v[1] if (isinstance(sp_v, tuple) and sp_v[0] == "SP") else None
                            )
                            saved_fr = prune_frame(cur_regs, cur_frame)
                            callee_regs = dict(cur_regs)
                            callee_regs[13] = ("SP", 0)
                            callee_regs[14] = "RET_ADDR"
                            new_cs = cstack + ((idx + 1, t_idx, fn, cur_sp_off, saved_fr),)
                            wl.append((t_idx, new_cs, cur_flags, tuple(sorted(callee_regs.items())), ()))
                        else:
                            wl.append(
                                (
                                    t_idx,
                                    cstack,
                                    cur_flags,
                                    tuple(sorted(cur_regs.items())),
                                    prune_frame(cur_regs, cur_frame),
                                )
                            )
                        return
                    diagnostic_export = (settings_trace and fn == "settings_trace_save_boot" and
                        target_val in {0x000DB050, 0x000A449C, 0x000A4D84,
                                       0x000BFE50, 0x000A4400, 0x000A4504})
                    # Album worker completion on the UI thread. Stock View::Invalidate
                    # posts window damage (23cd34 -> 21ac04), without a display submission.
                    cover_invalidate = (entry_name == "hook_ui_dispatch_ev" and
                                        fn == "cover_dispatch" and target_val == 0x0021AC04)
                    if target_val in known_stock_targets or diagnostic_export or cover_invalidate:
                        finish_external_call_or_tail(is_call, cur_regs, cur_frame)
                        return
                    violations.append(
                        f"{entry_name}:{fn}@0x{a:06x}: unapproved indirect branch target 0x{target_val:08x}"
                    )
                    return

                if not strict_indirect and not is_xfade_taint(target_val):
                    finish_external_call_or_tail(is_call, cur_regs, cur_frame)
                    return
                violations.append(f"{entry_name}:{fn}@0x{a:06x}: unresolvable indirect branch ({t})")

            # 1. Direct B / BL
            if (w & 0x0E000000) == 0x0A000000:
                is_link = bool(w & 0x01000000)
                imm24 = w & 0xFFFFFF
                if imm24 & 0x800000:
                    imm24 -= 0x1000000
                tgt = (a + 8 + (imm24 << 2)) & 0xFFFFFFFF
                handle_pc_write(tgt, is_link, exec_f_tup, regs, frame)
                continue

            # 2. BX / BLX Rm
            if (w & 0x0FFFFFF0) in (0x012FFF10, 0x012FFF30):
                rm = w & 0xF
                tval: object = (a + 8) if rm == 15 else regs.get(rm)
                is_blx = ((w & 0x0FFFFFF0) == 0x012FFF30) or (
                    rm != 14 and regs.get(14) == ((a + 4) & 0xFFFFFFFF)
                )
                handle_pc_write(tval, is_blx, exec_f_tup, regs, frame)
                continue

            # 3. LDM / STM
            if (w & 0x0E000000) == 0x08000000:
                p_bit = (w >> 24) & 1
                u_bit = (w >> 23) & 1
                w_bit = (w >> 21) & 1
                l_bit = (w >> 20) & 1
                rn = (w >> 16) & 0xF
                reg_mask = w & 0xFFFF
                rlist = [r for r in range(16) if (reg_mask >> r) & 1]
                cnt = len(rlist)
                if cnt == 0:
                    continue
                base_v: object = (a + 8) if rn == 15 else regs.get(rn)
                if u_bit == 1:
                    low_off = 4 if p_bit else 0
                    wb_off = 4 * cnt
                else:
                    low_off = (-4 * cnt) if p_bit else (-4 * cnt + 4)
                    wb_off = -4 * cnt
                if isinstance(base_v, tuple) and base_v[0] == "SP":
                    sp_off = base_v[1]
                    if l_bit == 0:
                        for k, r in enumerate(rlist):
                            val = (a + 8) if r == 15 else regs.get(r)
                            slot = sp_off + low_off + 4 * k
                            if val is not None:
                                frame[slot] = val
                            else:
                                frame.pop(slot, None)
                        if w_bit:
                            regs[rn] = ("SP", sp_off + wb_off)
                        push_seq(idx + 1, exec_f_tup, regs, frame)
                    else:
                        pc_val: object = None
                        for k, r in enumerate(rlist):
                            slot = sp_off + low_off + 4 * k
                            val = frame.get(slot)
                            if r == 15:
                                if (
                                    val is None
                                    and not cstack
                                    and slot >= 0
                                    and entry_name in MID_FUNC_STOCK_FRAME_HOOKS
                                ):
                                    pc_val = "RET_ADDR"
                                else:
                                    pc_val = val
                            elif val is not None:
                                regs[r] = val
                            else:
                                regs.pop(r, None)
                        if w_bit and rn not in rlist:
                            regs[rn] = ("SP", sp_off + wb_off)
                        if 15 in rlist:
                            handle_pc_write(pc_val, False, drop_zregs(exec_f_tup, rlist), regs, frame)
                        else:
                            push_seq(
                                idx + 1,
                                drop_zregs(exec_f_tup, rlist + ([rn] if w_bit else [])),
                                regs,
                                frame,
                            )
                else:
                    eff_blk = (
                        "XFADE_TAINT"
                        if base_v == "XFADE_TAINT"
                        else (((base_v + low_off) & 0xFFFFFFFF) if isinstance(base_v, int) else None)
                    )
                    check_xfade_span(entry_name, fn, a, "ldm" if l_bit else "stm", eff_blk, 4 * cnt)
                    if l_bit:
                        for r in rlist:
                            if r != 15:
                                regs.pop(r, None)
                    if w_bit and not (l_bit and rn in rlist):
                        wb_v = addr_offset(base_v, abs(wb_off), wb_off >= 0)
                        if wb_v is not None:
                            regs[rn] = wb_v
                        else:
                            regs.pop(rn, None)
                    if l_bit and 15 in rlist:
                        handle_pc_write(None, False, exec_f_tup, regs, frame)
                    else:
                        mod_r = (rlist if l_bit else []) + ([rn] if w_bit else [])
                        push_seq(idx + 1, drop_zregs(exec_f_tup, mod_r), regs, frame)
                continue

            # 4. LDR / STR / LDRB / STRB
            if (w & 0x0C000000) == 0x04000000:
                i_reg = (w >> 25) & 1
                p_bit = (w >> 24) & 1
                u_bit = (w >> 23) & 1
                b_bit = (w >> 22) & 1
                w_bit = (w >> 21) & 1
                l_bit = (w >> 20) & 1
                rn = (w >> 16) & 0xF
                rd = (w >> 12) & 0xF
                base_v = (a + 8) if rn == 15 else regs.get(rn)
                off_v = (
                    (w & 0xFFF)
                    if i_reg == 0
                    else eval_shifted_rm(w, a, regs, flags.get("CS") if flags else None)
                )
                post_addr = addr_offset(base_v, off_v, bool(u_bit))
                eff = post_addr if p_bit else base_v
                do_wb = (p_bit == 0) or (w_bit == 1)

                if (
                    rn == 15
                    and l_bit == 1
                    and b_bit == 0
                    and not do_wb
                    and isinstance(eff, int)
                    and eff in wmap
                ):
                    lw = wmap[eff]
                    if rd == 15:
                        is_call = regs.get(14) == ((a + 4) & 0xFFFFFFFF)
                        handle_pc_write(lw, is_call, exec_f_tup, regs, frame)
                    else:
                        regs[rd] = lw
                        push_seq(idx + 1, drop_zregs(exec_f_tup, [rd]), regs, frame)
                    continue

                if isinstance(eff, tuple) and eff[0] == "SP":
                    sp_slot = eff[1]
                    if do_wb and rn != 15 and not (l_bit and rd == rn):
                        if post_addr is not None:
                            regs[rn] = post_addr
                        else:
                            regs.pop(rn, None)
                    if l_bit == 0:
                        sval = (a + 12) if rd == 15 else regs.get(rd)
                        if b_bit == 0 and sval is not None:
                            frame[sp_slot] = sval
                        else:
                            frame.pop(sp_slot, None)
                        push_seq(idx + 1, drop_zregs(exec_f_tup, [rn] if do_wb else []), regs, frame)
                    else:
                        lval = frame.get(sp_slot) if b_bit == 0 else None
                        if rd == 15:
                            handle_pc_write(lval, False, exec_f_tup, regs, frame)
                        else:
                            if lval is not None:
                                regs[rd] = lval
                            else:
                                regs.pop(rd, None)
                            push_seq(
                                idx + 1,
                                drop_zregs(exec_f_tup, [rd] + ([rn] if do_wb else [])),
                                regs,
                                frame,
                            )
                    continue

                check_xfade_span(entry_name, fn, a, "ldr" if l_bit else "str", eff, 1 if b_bit else 4)
                if do_wb and rn != 15 and not (l_bit and rd == rn):
                    if post_addr is not None:
                        regs[rn] = post_addr
                    else:
                        regs.pop(rn, None)
                if l_bit == 1:
                    if rd == 15:
                        handle_pc_write(None, False, exec_f_tup, regs, frame)
                        continue
                    if b_bit == 0 and isinstance(eff, int) and eff in const_words:
                        regs[rd] = const_words[eff]
                    elif b_bit == 1 and isinstance(eff, int) and eff in const_bytes:
                        regs[rd] = const_bytes[eff]
                    else:
                        regs.pop(rd, None)
                mod_mem = ([rd] if l_bit else []) + ([rn] if do_wb else [])
                push_seq(idx + 1, drop_zregs(exec_f_tup, mod_mem), regs, frame)
                continue

            # 5. Multiply / Swap / Halfword & Signed Data Transfer
            if (w & 0x0E000090) == 0x00000090:
                sh_bits = (w >> 5) & 3
                if sh_bits == 0:
                    if (w & 0x0FB00FF0) == 0x01000090:
                        b_bit = (w >> 22) & 1
                        rn = (w >> 16) & 0xF
                        rd = (w >> 12) & 0xF
                        check_xfade_span(entry_name, fn, a, "swp", regs.get(rn), 1 if b_bit else 4)
                        regs.pop(rd, None)
                        push_seq(idx + 1, drop_zregs(exec_f_tup, [rd]), regs, frame)
                        continue
                    if (w & 0x0FC000F0) == 0x00000090:
                        s_bit = (w >> 20) & 1
                        rd_mul = (w >> 16) & 0xF
                        regs.pop(rd_mul, None)
                        push_seq(
                            idx + 1,
                            (("ZREG", rd_mul),) if s_bit else drop_zregs(exec_f_tup, [rd_mul]),
                            regs,
                            frame,
                        )
                        continue
                    if (w & 0x0F8000F0) == 0x00800090:
                        s_bit = (w >> 20) & 1
                        rd_hi = (w >> 16) & 0xF
                        rd_lo = (w >> 12) & 0xF
                        regs.pop(rd_hi, None)
                        regs.pop(rd_lo, None)
                        push_seq(
                            idx + 1,
                            None if s_bit else drop_zregs(exec_f_tup, [rd_hi, rd_lo]),
                            regs,
                            frame,
                        )
                        continue
                    violations.append(f"{entry_name}:{fn}@0x{a:06x}: unhandled mul/ext 0x{w:08x}")
                    continue

                p_bit = (w >> 24) & 1
                u_bit = (w >> 23) & 1
                i_imm = (w >> 22) & 1
                w_bit = (w >> 21) & 1
                l_bit = (w >> 20) & 1
                rn = (w >> 16) & 0xF
                rd = (w >> 12) & 0xF
                base_v = (a + 8) if rn == 15 else regs.get(rn)
                off_v = (
                    (((w >> 4) & 0xF0) | (w & 0xF))
                    if i_imm
                    else ((a + 8) if (w & 0xF) == 15 else regs.get(w & 0xF))
                )
                post_addr = addr_offset(base_v, off_v, bool(u_bit))
                eff = post_addr if p_bit else base_v
                do_wb = (p_bit == 0) or (w_bit == 1)
                is_double = (l_bit == 0) and (sh_bits in (2, 3))
                is_load = (l_bit == 1) or (l_bit == 0 and sh_bits == 2)
                nbytes = 8 if is_double else (1 if sh_bits == 2 else 2)
                if isinstance(eff, tuple) and eff[0] == "SP":
                    frame.pop(eff[1], None)
                    if is_double:
                        frame.pop(eff[1] + 4, None)
                else:
                    check_xfade_span(entry_name, fn, a, "ldr" if is_load else "str", eff, nbytes)
                if do_wb and rn != 15 and not (is_load and rd == rn):
                    if post_addr is not None:
                        regs[rn] = post_addr
                    else:
                        regs.pop(rn, None)
                if is_load:
                    if sh_bits == 2 and l_bit == 1 and isinstance(eff, int) and eff in const_bytes:
                        cb = const_bytes[eff]
                        regs[rd] = (cb | 0xFFFFFF00) if (cb & 0x80) else cb
                    else:
                        regs.pop(rd, None)
                    if is_double:
                        regs.pop(rd + 1, None)
                mod_hw = ([rd, rd + 1] if (is_load and is_double) else ([rd] if is_load else [])) + (
                    [rn] if do_wb else []
                )
                push_seq(idx + 1, drop_zregs(exec_f_tup, mod_hw), regs, frame)
                continue

            # 6. MRS / MSR
            if (w & 0x0F900000) == 0x01000000 or (w & 0x0F900000) == 0x03000000:
                if (w & 0x0FBF0FFF) == 0x010F0000:
                    rd = (w >> 12) & 0xF
                    regs.pop(rd, None)
                    push_seq(idx + 1, drop_zregs(exec_f_tup, [rd]), regs, frame)
                    continue
                if (w & 0x0FB0FFF0) == 0x0120F000 or (w & 0x0FB0F000) == 0x0320F000:
                    field_mask = (w >> 16) & 0xF
                    push_seq(idx + 1, None if (field_mask & 0x8) else exec_f_tup, regs, frame)
                    continue
                violations.append(f"{entry_name}:{fn}@0x{a:06x}: unhandled misc insn 0x{w:08x}")
                continue

            # 7. Data Processing
            if (w & 0x0C000000) == 0x00000000:
                i_imm = (w >> 25) & 1
                opc = (w >> 21) & 0xF
                s_bit = (w >> 20) & 1
                rn = (w >> 16) & 0xF
                rd = (w >> 12) & 0xF
                reg_shift = (i_imm == 0) and bool(w & 0x10)
                op1: object = ((a + 12) if reg_shift else (a + 8)) if rn == 15 else regs.get(rn)
                carry_prev = flags.get("CS") if flags else None
                if i_imm:
                    imm8 = w & 0xFF
                    rot = ((w >> 8) & 0xF) * 2
                    op2: object = (
                        imm8 if rot == 0 else (((imm8 >> rot) | (imm8 << (32 - rot))) & 0xFFFFFFFF)
                    )
                else:
                    op2 = eval_shifted_rm(w, a, regs, carry_prev)

                if opc == 10:  # CMP
                    cfl: tuple[tuple[str, int | bool], ...] | None = make_sub_flags(op1, op2)
                    if cfl is None and op1 is None and op2 == 0 and rn != 15:
                        cfl = (("ZREG", rn),)
                    push_seq(idx + 1, cfl, regs, frame)
                    continue
                if opc == 11:  # CMN
                    push_seq(idx + 1, make_add_flags(op1, op2), regs, frame)
                    continue
                if opc == 8:  # TST
                    tres: object = (
                        0
                        if (op1 == 0 or op2 == 0)
                        else (((op1 & op2) & 0xFFFFFFFF) if (isinstance(op1, int) and isinstance(op2, int)) else None)
                    )
                    tfl: tuple[tuple[str, int | bool], ...] | None = make_logic_flags(
                        tres, carry_prev if isinstance(carry_prev, bool) else None
                    )
                    if (
                        tfl is None
                        and op1 is None
                        and not i_imm
                        and (w & 0xFF0) == 0
                        and (w & 0xF) == rn
                        and rn != 15
                    ):
                        tfl = (("ZREG", rn),)
                    push_seq(idx + 1, tfl, regs, frame)
                    continue
                if opc == 9:  # TEQ
                    tres = ((op1 ^ op2) & 0xFFFFFFFF) if (isinstance(op1, int) and isinstance(op2, int)) else None
                    tfl = make_logic_flags(tres, carry_prev if isinstance(carry_prev, bool) else None)
                    if tfl is None and op1 is None and op2 == 0 and rn != 15:
                        tfl = (("ZREG", rn),)
                    push_seq(idx + 1, tfl, regs, frame)
                    continue

                res: object = None
                next_fl: tuple[tuple[str, int | bool], ...] | None = exec_f_tup
                cbool = carry_prev if isinstance(carry_prev, bool) else None
                if opc == 0:  # AND
                    if op1 == 0 or op2 == 0:
                        res = 0
                    elif isinstance(op1, int) and isinstance(op2, int):
                        res = (op1 & op2) & 0xFFFFFFFF
                    elif is_xfade_taint(op1) or is_xfade_taint(op2):
                        res = "XFADE_TAINT"
                    if s_bit:
                        next_fl = make_logic_flags(res, cbool)
                elif opc == 1:  # EOR
                    if isinstance(op1, int) and isinstance(op2, int):
                        res = (op1 ^ op2) & 0xFFFFFFFF
                    elif op2 == 0:
                        res = op1
                    elif op1 == 0:
                        res = op2
                    elif is_xfade_taint(op1) or is_xfade_taint(op2):
                        res = "XFADE_TAINT"
                    if s_bit:
                        next_fl = make_logic_flags(res, cbool)
                elif opc == 2:  # SUB
                    res = addr_offset(op1, op2, False)
                    if s_bit:
                        next_fl = make_sub_flags(op1, op2)
                elif opc == 3:  # RSB
                    res = addr_offset(op2, op1, False)
                    if s_bit:
                        next_fl = make_sub_flags(op2, op1)
                elif opc == 4:  # ADD
                    if isinstance(op2, tuple) and op2[0] == "SP" and isinstance(op1, int):
                        res = addr_offset(op2, op1, True)
                    else:
                        res = addr_offset(op1, op2, True)
                    if s_bit:
                        next_fl = make_add_flags(op1, op2)
                elif opc == 5:  # ADC
                    if isinstance(op1, int) and isinstance(op2, int) and cbool is not None:
                        res = (op1 + op2 + (1 if cbool else 0)) & 0xFFFFFFFF
                    elif is_xfade_taint(op1) or is_xfade_taint(op2):
                        res = "XFADE_TAINT"
                    if s_bit:
                        next_fl = make_logic_flags(res)
                elif opc == 6:  # SBC
                    if isinstance(op1, int) and isinstance(op2, int) and cbool is not None:
                        res = (op1 - op2 - (0 if cbool else 1)) & 0xFFFFFFFF
                    elif is_xfade_taint(op1):
                        res = "XFADE_TAINT"
                    if s_bit:
                        next_fl = make_logic_flags(res)
                elif opc == 7:  # RSC
                    if isinstance(op1, int) and isinstance(op2, int) and cbool is not None:
                        res = (op2 - op1 - (0 if cbool else 1)) & 0xFFFFFFFF
                    elif is_xfade_taint(op2):
                        res = "XFADE_TAINT"
                    if s_bit:
                        next_fl = make_logic_flags(res)
                elif opc == 12:  # ORR
                    if op1 == 0:
                        res = op2
                    elif op2 == 0:
                        res = op1
                    elif isinstance(op1, int) and isinstance(op2, int):
                        res = (op1 | op2) & 0xFFFFFFFF
                    elif is_xfade_taint(op1) or is_xfade_taint(op2):
                        res = "XFADE_TAINT"
                    if s_bit:
                        next_fl = make_logic_flags(res, cbool)
                elif opc == 13:  # MOV
                    res = op2
                    if s_bit:
                        next_fl = make_logic_flags(res, cbool)
                elif opc == 14:  # BIC
                    if op1 == 0 or op2 == 0xFFFFFFFF:
                        res = 0
                    elif op2 == 0:
                        res = op1
                    elif isinstance(op1, int) and isinstance(op2, int):
                        res = (op1 & (~op2 & 0xFFFFFFFF)) & 0xFFFFFFFF
                    elif is_xfade_taint(op1):
                        res = "XFADE_TAINT"
                    if s_bit:
                        next_fl = make_logic_flags(res, cbool)
                elif opc == 15:  # MVN
                    if isinstance(op2, int):
                        res = (~op2) & 0xFFFFFFFF
                    if s_bit:
                        next_fl = make_logic_flags(res, cbool)

                if rd == 15:
                    is_call = (res != "RET_ADDR") and (regs.get(14) == ((a + 4) & 0xFFFFFFFF))
                    handle_pc_write(res, is_call, next_fl if not s_bit else None, regs, frame)
                else:
                    if res is not None:
                        regs[rd] = res
                    else:
                        regs.pop(rd, None)
                    if s_bit and next_fl is None and res is None:
                        next_fl = (("ZREG", rd),)
                    elif not s_bit:
                        next_fl = drop_zregs(next_fl, [rd])
                    push_seq(idx + 1, next_fl, regs, frame)
                continue

            violations.append(f"{entry_name}:{fn}@0x{a:06x}: unsupported opcode 0x{w:08x}")

        return top_return_r0s

    ui_rets = analyze_abort_entry("ui_is_up", strict_indirect=True)
    if ui_rets != {1}:
        violations.append(
            f"ui_is_up: post-UI xfade-abort return value must be {{1}} (got {sorted(map(str, ui_rets))})"
        )

    for pred_fn in ("xfade_bss_ready", "xfade_boot_enabled", "xfade_is_active"):
        if pred_fn in byname:
            prets = analyze_abort_entry(pred_fn, strict_indirect=True)
            if prets != {0}:
                violations.append(
                    f"{pred_fn}: post-UI xfade-abort return value must be {{0}} (got {sorted(map(str, prets))})"
                )

    # Compute exact reverse call-graph closure R of all functions referencing crossfade NOLOAD
    # literals (or xfade_try_init_post_dispatch), including direct B/BL and PATCH_ROM function
    # pointer literals, so every top-level hook that can transitively reach crossfade state is
    # symbolically executed without spinning on non-crossfade browse quicksort/collation loops.
    faddr_to_name = {addr: name for name, addr in byname.items()}
    cg_edges: dict[str, set[str]] = {name: set() for name in byname}
    for ia, iw, _, ifn in insns:
        if (iw & 0x0E000000) == 0x0A000000:
            imm24 = iw & 0xFFFFFF
            if imm24 & 0x800000:
                imm24 -= 0x1000000
            tgt = (ia + 8 + (imm24 << 2)) & 0xFFFFFFFF
            if tgt in faddr_to_name:
                cg_edges[ifn].add(faddr_to_name[tgt])
        elif iw in faddr_to_name:
            cg_edges[ifn].add(faddr_to_name[iw])
    rev_cg: dict[str, set[str]] = {}
    for src_fn, dst_fns in cg_edges.items():
        for dst_fn in dst_fns:
            rev_cg.setdefault(dst_fn, set()).add(src_fn)

    seed_fns = {
        f
        for f in fns_with_xfade_lits
        if f != "ui_try_latch_post_dispatch"
    } | {"xfade_try_init_post_dispatch"}
    rev_reachable = set(seed_fns)
    work_q = list(rev_reachable)
    while work_q:
        cur_f = work_q.pop()
        for caller_f in rev_cg.get(cur_f, ()):
            if caller_f not in rev_reachable:
                rev_reachable.add(caller_f)
                work_q.append(caller_f)

    strict_entries = {"hook_ui_dispatch_ev", *XFADE_HOOK_ENTRIES}
    for ename in sorted(strict_entries):
        if ename in byname:
            analyze_abort_entry(ename, strict_indirect=True)

    all_hooks = {x[2] for x in apply_patch.COMMON_BL_HOOKS if x[2] in byname}
    for d in (apply_patch.BL_HOOKS, apply_patch.B_HOOKS, apply_patch.PTR_HOOKS):
        for items in d.values():
            for x in items:
                if x[2] in byname:
                    all_hooks.add(x[2])
    if "hook_vrec_menulist_paint" in byname:
        all_hooks.add("hook_vrec_menulist_paint")
    for h in sorted(all_hooks & rev_reachable):
        if h not in strict_entries:
            analyze_abort_entry(h, strict_indirect=False)

    # Also verify every non-crossfade helper whose literal pool references crossfade NOLOAD
    # (excluding xfade-only internal helpers only called after xfade_bss_ready/xfade_is_active).
    xfade_only_internal = {
        "ui_try_latch_post_dispatch",
        "xfade_try_init_post_dispatch",
        "xfade_resolve_pdata_thread",
        "xfade_is_active_post_commit",
        "xfade_abort_now",
        "xfade_reclaim_fail_safe",
        "xfade_on_track_open",
        "xfade_try_pump_tail_slot",
        "xfade_query_pcmq_runway",
        "get_crossfade_mode",
    }
    for fname in sorted(fns_with_xfade_lits):
        if (
            fname not in strict_entries
            and fname not in all_hooks
            and fname not in xfade_only_internal
            and not fname.startswith("xfade_")
        ):
            analyze_abort_entry(fname, strict_indirect=False)

    if violations:
        uniq = list(dict.fromkeys(violations))
        detail = "\n  ".join(uniq[:20])
        raise SystemExit(
            f"ERROR: post-UI crossfade-abort isolation check failed in {elf_path} "
            f"({len(uniq)} violations):\n  {detail}"
        )


def check_elf_masked_and_no_fs(elf_path: Path, *, settings_trace: bool = False) -> None:
    objdump_bin = shutil.which("arm-none-eabi-objdump")
    if not objdump_bin:
        raise SystemExit("ERROR: arm-none-eabi-objdump not found in PATH")
    dis = subprocess.check_output([objdump_bin, "-d", str(elf_path)], text=True)
    patch_start, patch_end = STOCK_OSOS_LEN, STOCK_OSOS_LEN + 0x00020000
    forbidden_fs = {
        0x00122A0C: "STOCK_FS_BUILD_SPEC",
        0x000A449C: "STOCK_FS_OPEN_RO",
        0x000A4424: "STOCK_FS_OPEN_RW",
        0x000A4504: "STOCK_FS_READ",
        0x000A4400: "STOCK_FS_CLOSE",
        0x000DB050: "STOCK_FS_CREATE",
        0x000A4D84: "STOCK_FS_WRITE",
        0x000BFE50: "STOCK_FS_SYNC",
        0x000BBF1C: "STOCK_PREFERENCES_SAVE_IF_DIRTY",
        0x000DB090: "STOCK_FS_UNLINK",
        0x00093EA0: "STOCK_VOL_GET_STATE",
    }
    funcs: dict[int, tuple[str, list[tuple[int, int, str]]]] = {}
    cur_faddr = None
    for line in dis.splitlines():
        m_fn = re.match(r"^([0-9a-f]{8}) <([^>]+)>:$", line)
        if m_fn:
            cur_faddr = int(m_fn.group(1), 16)
            funcs[cur_faddr] = (m_fn.group(2), [])
            continue
        m_ins = re.match(r"^\s*([0-9a-f]+):\s+([0-9a-f]{8})\s+(.*)$", line)
        if m_ins and cur_faddr is not None:
            addr, word, txt = int(m_ins.group(1), 16), int(m_ins.group(2), 16), m_ins.group(3).strip()
            diagnostic_export = (settings_trace and
                funcs[cur_faddr][0] == "settings_trace_save_boot" and word in {
                    0x000DB050, 0x000A449C, 0x000A4D84, 0x000BFE50,
                    0x000A4400, 0x000A4504})
            # Settings commit uses only the native high-level saver, from
            # its dedicated post-dispatch helper. Raw FS remains forbidden.
            preferences_commit = (funcs[cur_faddr][0] ==
                "group_preferences_post_dispatch" and word == 0x000BBF1C)
            if word in forbidden_fs and not (diagnostic_export or preferences_commit):
                raise SystemExit(
                    f"ERROR: forbidden stock FS literal 0x{word:08x} ({forbidden_fs[word]}) "
                    f"in {elf_path} at 0x{addr:06x}"
                )
            funcs[cur_faddr][1].append((addr, word, txt))

    cond_re = r"(?:eq|ne|cs|hs|cc|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le|al)?"
    call_re = re.compile(rf"^(blx?{cond_re}|bx{cond_re})\s+(.*)$")
    masked_callees: set[int] = set()
    for faddr, (fname, insns) in funcs.items():
        if fname == "xfade_irq_save":
            continue
        worklist = [i + 1 for i, (_, _, t) in enumerate(insns) if "<xfade_irq_save>" in t]
        if not worklist:
            continue
        addr_to_idx = {a: i for i, (a, _, _) in enumerate(insns)}
        visited: set[int] = set()
        while worklist:
            idx = worklist.pop()
            if idx in visited or idx < 0 or idx >= len(insns):
                continue
            visited.add(idx)
            a, w, t = insns[idx]
            if t.startswith(".word") or t.startswith("andeq"):
                continue
            if t.startswith("msr\tCPSR_c") or t.startswith("msr CPSR_c"):
                continue
            if w == 0xE12FFF1E or (t.startswith("pop") and "pc" in t):
                raise SystemExit(f"ERROR: return while IRQ-masked in {fname} @ 0x{a:06x}")
            mc = call_re.match(t)
            if mc:
                mt = re.match(r"^([0-9a-f]+)\s+<([^>]+)>", mc.group(2))
                if not mt or not mc.group(1).startswith("bl"):
                    raise SystemExit(f"ERROR: indirect call while IRQ-masked in {fname} @ 0x{a:06x}: {t}")
                taddr = int(mt.group(1), 16)
                if not (patch_start <= taddr < patch_end):
                    raise SystemExit(
                        f"ERROR: stock/external call while IRQ-masked in {fname} @ 0x{a:06x} -> 0x{taddr:08x}"
                    )
                masked_callees.add(taddr)
                worklist.append(idx + 1)
                continue
            mb = re.match(rf"^b({cond_re})\s+([0-9a-f]+)\s+<", t)
            if mb:
                tgt = int(mb.group(2), 16)
                if tgt not in addr_to_idx:
                    raise SystemExit(f"ERROR: tail branch while IRQ-masked in {fname} @ 0x{a:06x}: {t}")
                worklist.append(addr_to_idx[tgt])
                if mb.group(1) != "":
                    worklist.append(idx + 1)
                continue
            worklist.append(idx + 1)

    seen_callees: set[int] = set()
    stack = list(masked_callees)
    while stack:
        ca = stack.pop()
        if ca in seen_callees:
            continue
        seen_callees.add(ca)
        cname, cinsns = funcs[ca]
        for a, w, t in cinsns:
            if t.startswith(".word") or t.startswith("andeq") or w == 0xE12FFF1E:
                continue
            mc = call_re.match(t)
            if mc:
                mt = re.match(r"^([0-9a-f]+)\s+<([^>]+)>", mc.group(2))
                if not mt or not mc.group(1).startswith("bl"):
                    raise SystemExit(
                        f"ERROR: indirect call in masked helper {cname} @ 0x{a:06x}: {t}"
                    )
                taddr = int(mt.group(1), 16)
                if not (patch_start <= taddr < patch_end):
                    raise SystemExit(
                        f"ERROR: stock/external call in masked helper {cname} @ 0x{a:06x} -> 0x{taddr:08x}"
                    )
                stack.append(taddr)


def check_elf_cop_coherence(elf_path: Path) -> None:
    """Audit COP hook closure for cached literals and synthesized constant addresses.

    Track ARM immediate arithmetic and literal loads along CFG edges. Runtime
    stock pointers remain stock's responsibility; shared patch objects must be
    linked in the disjoint uncached page. Precommit/abort checks separately prove
    the publication gates, including both physical aliases.
    """
    dis = subprocess.check_output(
        ["arm-none-eabi-objdump", "-d", "-z", "-m", "armv4t", str(elf_path)], text=True)
    words, names, owner = {}, {}, {}
    fn = None
    for line in dis.splitlines():
        m = re.match(r"^([0-9a-f]{8}) <([^>]+)>:$", line)
        if m:
            fn = m[2]
            names[fn] = int(m[1], 16)
        m = re.match(r"^\s*([0-9a-f]+):\s+([0-9a-f]{8})\s+(.*)$", line)
        if m and fn:
            a, w = int(m[1], 16), int(m[2], 16)
            words[a] = (w, m[3])
            owner[a] = fn
    forbidden_calls = {0x25a974, 0x193090, 0xa614c}
    allowed_cached = {LATCH_ONCE_ADDR, UI_READY_500_ADDR}

    def reject(v: int, a: int) -> None:
        if (PATCH_RAM_MIN <= v < PATCH_RAM_MAX or
                0x10800000 <= v < 0x14000000 and v not in allowed_cached or
                v in forbidden_calls):
            raise SystemExit(f"ERROR: COP cached/CPU-only address 0x{v:08x} at {owner[a]}:0x{a:08x}")

    pending = [names[n] for n in (
        "hook_xfade_cross_codec", "hook_xfade_set_chunk",
        "hook_pcmq_set_slots", "hook_xfade_audio_eof") if n in names]
    seen_functions = set()
    function_steps = 0
    while pending:
        function_steps += 1
        check_cfg_budget("COP closure", function_steps, len(seen_functions), len(pending), "function worklist")
        start = pending.pop()
        if start in seen_functions:
            continue
        seen_functions.add(start)
        fname = owner[start]
        # Include literals even on paths whose condition cannot be resolved here.
        for a, (w, _) in words.items():
            if owner[a] != fname:
                continue
            if words[a][1].startswith(".word"):
                reject(w, a)
            if w in owner:
                pending.append(w)
            if (w & 0x0e000000) == 0x0a000000:
                imm = w & 0xffffff
                if imm & 0x800000:
                    imm -= 0x1000000
                target = (a + 8 + (imm << 2)) & 0xffffffff
                reject(target, a)
                if target in owner:
                    pending.append(target)
        wl, joined = [(start, ())], {}
        steps = 0
        while wl:
            steps += 1
            check_cfg_budget("COP:" + fname, steps, len(joined), len(wl), "instruction worklist")
            a, state = wl.pop()
            if a not in words or owner[a] != fname:
                continue
            incoming = dict(state)
            if a in joined:
                merged = {r: v for r, v in joined[a].items() if incoming.get(r) == v}
                if merged == joined[a]:
                    continue
                incoming = merged
            joined[a] = incoming
            regs = dict(incoming)
            state = tuple(sorted(incoming.items()))
            regs[15] = a + 8
            w, text_ins = words[a]
            if text_ins.startswith('.word'):
                continue
            cc = w >> 28
            if cc != 0xe:
                wl.append((a + 4, state))
            if (w & 0x0e000000) == 0x0a000000:
                imm = w & 0xffffff
                if imm & 0x800000:
                    imm -= 0x1000000
                target = (a + 8 + (imm << 2)) & 0xffffffff
                if w & 0x01000000:
                    for r in (0, 1, 2, 3, 12, 14):
                        regs.pop(r, None)
                else:
                    wl.append((target, state))
                    continue
            elif (w & 0x0c000000) == 0x04000000:
                rn, rd = (w >> 16) & 15, (w >> 12) & 15
                base = regs.get(rn)
                off = w & 0xfff if not w & 0x02000000 else None
                ea = None if base is None or off is None else (base + (off if w & 0x00800000 else -off)) & 0xffffffff
                if ea is not None:
                    reject(ea, a)
                if w & 0x00100000:
                    regs.pop(rd, None)
                    if rn == 15 and ea in words:
                        val = words[ea][0]
                        reject(val, a)
                        regs[rd] = val
                if rn != 15 and (w & 0x00200000 or not w & 0x01000000):
                    regs.pop(rn, None)
                if rd == 15:
                    continue
            elif (w & 0x0c000000) == 0 and (w & 0x0ffffff0) != 0x012fff10:
                op, rn, rd = (w >> 21) & 15, (w >> 16) & 15, (w >> 12) & 15
                if w & 0x02000000:
                    rot, imm = ((w >> 8) & 15) * 2, w & 255
                    rhs = ((imm >> rot) | (imm << (32 - rot))) & 0xffffffff if rot else imm
                else:
                    rhs = regs.get(w & 15) if not w & 0xff0 else None
                lhs = regs.get(rn)
                val = None
                if op == 13:
                    val = rhs
                elif lhs is not None and rhs is not None:
                    val = {0: lambda: lhs & rhs, 2: lambda: lhs-rhs,
                           4: lambda: lhs+rhs, 12: lambda: lhs | rhs,
                           14: lambda: lhs & ~rhs}.get(op, lambda: None)()
                if op not in (8, 9, 10, 11):
                    regs.pop(rd, None)
                    if val is not None:
                        regs[rd] = val & 0xffffffff
                    if rd == 15:
                        continue
            elif (w & 0x0ffffff0) == 0x012fff10:
                continue
            elif (w & 0x0e100000) == 0x08100000:
                for r in range(16):
                    if w & (1 << r):
                        regs.pop(r, None)
                if w & (1 << 15):
                    continue
            regs.pop(15, None)
            wl.append((a + 4, tuple(sorted(regs.items()))))


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify release & test build manifest and binary diffs")
    ap.add_argument("--check-elf", default="", help="Run build-time ELF symbol/masked/pre-commit NOLOAD checks")
    ap.add_argument("--patches", default="", help="Comma-separated active patches for --check-elf")
    args = ap.parse_args()

    if args.check_elf:
        pset = {p.strip() for p in args.patches.split(",") if p.strip()}
        is_rel = not any(p in pset for p in ("live_fb", "vrec", "batprof", "harness"))
        elf_p = Path(args.check_elf)
        check_elf_masked_and_no_fs(elf_p, settings_trace="settings_trace" in pset)
        check_elf_no_precommit_noload(elf_p, is_release=is_rel)
        check_elf_post_ui_xfade_abort(elf_p, is_release=is_rel, settings_trace="settings_trace" in pset)
        check_elf_cop_coherence(elf_p)
        return 0

    ap.error("supply --check-elf")

if __name__ == "__main__":
    sys.exit(main())
