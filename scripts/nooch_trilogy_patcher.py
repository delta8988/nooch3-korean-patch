#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
nooch_trilogy_patcher.py - Nooch 1·2·3 통합 한글패처 v1.0 (GUI + CLI)

특징:
  - Nooch 1, Nooch 2, Nooch 3 모두 자동 판별 및 일괄/개별 패치 지원
  - 입력 지원: .hdi, .nhd, .fdi (단일 또는 다중 디스크), .d88, .zip, 폴더 (드래그&드롭 / 파일 선택)
  - 출력 형태: 원본 미디어 무변경, 부팅 가능한 단일 폰트리스 한국어 .hdi 생성
  - 폰트리스(Fontless) 내장 한글: PC-98 하드웨어 GAIJI(INT 18h AH=1Ah) + KRFONT16.DAT 내장
    -> 별도 에뮬레이터 폰트 파일(anex86.bmp) 설치 불필요!
  - 2벌식 조합식 한글 이름 입력기(완성형 2,350자 + 자모 51자) 및 기본 주인공 이름 '우메치요' 적용
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import queue
import re
import struct
import sys
import threading
import zipfile
from pathlib import Path
from typing import Callable

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

def _detect_bundle_target() -> int | None:
    try:
        zp = resource_path("patch_bundle.zip")
        if zp.exists():
            with zipfile.ZipFile(zp, "r") as zf:
                meta_name = "meta.json" if "meta.json" in zf.namelist() else "dos_template/meta.json"
                meta = json.loads(zf.read(meta_name).decode("utf-8"))
                tg = meta.get("target_game")
                if tg in (1, 2, 3):
                    return int(tg)
    except Exception:
        pass
    return None


APP_VERSION = "v1.0"
TARGET_GAME: int | None = None  # 지연 로드 (번들 경로 확인 후 결정)


def get_app_info() -> tuple[int | None, str, str]:
    """(target_game, app_title, target_label) 반환."""
    global TARGET_GAME
    if TARGET_GAME is None:
        TARGET_GAME = _detect_bundle_target()
    if TARGET_GAME in (1, 2, 3):
        return TARGET_GAME, f"Nooch {TARGET_GAME} 한글패처 {APP_VERSION}", f"Nooch {TARGET_GAME}"
    return None, f"Nooch 1·2·3 통합 한글패처 {APP_VERSION}", "Nooch 1·2·3"

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import build_hdi
import gaiji_font_patch
import hangul_name_patch
import n1_codec
import nooch_extra_translations
import nooch_patcher
import pc98_korean

FLOPPY_EXTS = {".fdi", ".d88", ".d98", ".hdm"}
HDD_EXTS = {".hdi", ".nhd"}
ARCHIVE_EXTS = {".zip"}
BOOT_KERNEL = {"IO.SYS", "MSDOS.SYS", "IPL.SYS", "BNBEE.SYS", "COMMAND.COM", "HIMEM.SYS"}


def resource_path(rel: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", SCRIPT_DIR))
    p = base / rel
    if p.exists():
        return p
    return SCRIPT_DIR / rel


# ---------------------------------------------------------------------------
# 1. 클린 번들 로더 (patch_bundle.zip — 원문 대사/OS 바이너리 0바이트)
# ---------------------------------------------------------------------------
class CleanFat12Template:
    """외부 MS-DOS 바이너리를 일절 포함하지 않는 순수 Python PC-98 FAT12 HDI 템플릿.
    사용자가 제공한 플로피(.fdi/.d88)에 DOS 시스템 파일이 있으면 그대로 추출하여 탑재합니다."""
    def __init__(self, user_files: list[dict] | None = None):
        ss, sp, hd = 512, 17, 8
        self.cylbytes: int = ss * sp * hd  # 69,632 bytes
        self.fat_id: int = 0xF8
        self.bp: dict = {
            "bps": ss,
            "spc": 8,       # 4KB cluster
            "res": 2,
            "nfats": 2,
            "nroot": 512,
            "media": 0xF8,
            "spf": 12,
            "spt": sp,
            "heads": hd,
            "hidden": sp * hd,
        }
        # 순수 생성 NEC PC-98 실린더 0 (IPL1 시그니처 + 32B 파티션 엔트리)
        cyl0 = bytearray(self.cylbytes)
        cyl0[0:4] = b"\xEB\x1C\x90\x00"
        cyl0[4:8] = b"IPL1"
        cyl0[510:512] = b"\x55\xAA"
        # 파티션 엔트리 0 (offset 512): MID=0xA1(MS-DOS), SID=0x81, start cyl=1
        pe = bytearray(32)
        pe[0] = 0xA1
        pe[1] = 0x81
        struct.pack_into("<H", pe, 10, 1)  # sc = 1
        pe[16:32] = b"MS-DOS          "
        cyl0[512:544] = pe
        self.cyl0: bytes = bytes(cyl0)

        # 순수 생성 FAT12 PBR (1,024B)
        pbr = bytearray(1024)
        pbr[0:3] = b"\xEB\x3C\x90"
        pbr[3:11] = b"PC98FAT "
        struct.pack_into("<HBHBHHBHHH", pbr, 11, ss, 8, 2, 2, 512, 0, 0xF8, 12, sp, hd)
        pbr[510:512] = b"\x55\xAA"
        self.pbr: bytes = bytes(pbr)

        # 사용자가 입력한 플로피에서 DOS 시스템 파일만 추출(존재하는 경우)
        self.sysfiles: list[dict] = []
        if user_files:
            order = ("IO.SYS", "MSDOS.SYS", "COMMAND.COM", "HIMEM.SYS")
            by_name = {f["path"].upper().split("\\")[-1]: f for f in user_files if f.get("kind", "F") == "F"}
            for nm in order:
                if nm in by_name:
                    f = by_name[nm]
                    self.sysfiles.append({
                        "kind": "F",
                        "path": nm,
                        "entry": f["entry"],
                        "data": f["data"],
                    })
        self.batkey = None


def _template_from_nhd(buf: bytes, items: list[dict]) -> CleanFat12Template:
    """사용자의 NHD 이미지에서 IPL/PBR/DOS 시스템 파일을 직접 추출."""
    hs = struct.unpack_from("<I", buf, 0x110)[0]
    cyl, hd, sp, ss = struct.unpack_from("<IHHH", buf, 0x114)
    poff = _find_pc98_fat_offset(buf, hs, ss, sp, hd)
    bp, _ = build_hdi.read_fat_volume(buf, poff)
    tpl = CleanFat12Template(items)
    cylbytes = ss * sp * hd
    if hs + cylbytes <= len(buf) and poff + 1024 <= len(buf):
        tpl.cylbytes = cylbytes
        tpl.cyl0 = buf[hs : hs + cylbytes]
        tpl.pbr = buf[poff : poff + 1024]
        tpl.bp = bp
        fat_off = poff + bp["res"] * bp["bps"]
        if fat_off < len(buf):
            tpl.fat_id = buf[fat_off]
    return tpl


def _h2(text: str) -> str:
    return hashlib.sha256(text[:2].encode("utf-8")).hexdigest()[:6]


def _hfull(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class PatchBundle:
    def __init__(self, zip_path: Path | None = None):
        self.zip_path = zip_path or resource_path("patch_bundle.zip")
        if not self.zip_path.exists():
            raise FileNotFoundError(f"패치 데이터 번들을 찾을 수 없습니다: {self.zip_path}")
        self._zf = zipfile.ZipFile(self.zip_path, "r")
        meta = json.loads(self._zf.read("meta.json").decode("utf-8"))
        self.target_game: int | None = meta.get("target_game")
        self.krfont16: bytes = self._zf.read("KRFONT16.DAT")
        self._hash_cache: dict[int, dict] = {}

    def get_hash_table(self, game_num: int) -> dict:
        if game_num not in self._hash_cache:
            self._hash_cache[game_num] = json.loads(
                self._zf.read(f"data/n{game_num}_hash.json").decode("utf-8")
            )
        return self._hash_cache[game_num]


def _split_and_patch_text_stream_hashed(
    decoded_str: str,
    sec_buckets: dict[str, list[list]],
    glob_buckets: dict[str, list[list]],
    var_placeholder: str,
    var_token: bytes,
    esc4_mode: bool = True,
) -> tuple[bytes, int]:
    """원본 일본어 문자열을 저장하지 않고 단방향 SHA-256 해시 버킷만으로 스트림 치환."""
    n = len(decoded_str)
    if n == 0 or (not sec_buckets and not glob_buckets):
        return nooch_patcher._encode_cmd_segment(decoded_str, esc4_mode=esc4_mode), 0

    # 이 파일에 실제로 등장하는 2글자 바이그램만 해시 캐싱 -> O(N) 고속 매칭
    bigram_cands: dict[str, list[tuple[int, str, str]]] = {}
    unique_bi = {decoded_str[k : k + 2] for k in range(n)}
    for bi in unique_bi:
        bk = _h2(bi)
        s_lst = sec_buckets.get(bk)
        g_lst = glob_buckets.get(bk)
        if not s_lst and not g_lst:
            continue
        merged: list[tuple[int, int, str, str]] = []
        seen_lfh: set[tuple[int, str]] = set()
        if s_lst:
            for L, fh, kr in s_lst:
                seen_lfh.add((L, fh))
                merged.append((-L, 0, fh, kr))
        if g_lst:
            for L, fh, kr in g_lst:
                if (L, fh) not in seen_lfh:
                    merged.append((-L, 1, fh, kr))
        merged.sort(key=lambda x: (x[0], x[1]))
        bigram_cands[bi] = [(-negL, fh, kr) for negL, _, fh, kr in merged]

    if not bigram_cands:
        return nooch_patcher._encode_cmd_segment(decoded_str, esc4_mode=esc4_mode), 0

    out = bytearray()
    i = 0
    patched = 0
    in_cmd_buf: list[str] = []

    def flush_cmd():
        if in_cmd_buf:
            out.extend(nooch_patcher._encode_cmd_segment("".join(in_cmd_buf), esc4_mode=esc4_mode))
            in_cmd_buf.clear()

    while i < n:
        bi = decoded_str[i : i + 2]
        cands = bigram_cands.get(bi)
        matched_len = 0
        matched_kr = None
        if cands:
            for L, fh, kr in cands:
                if i + L <= n and _hfull(decoded_str[i : i + L]) == fh:
                    matched_len = L
                    matched_kr = kr
                    break
        if matched_kr is not None:
            flush_cmd()
            out.extend(
                pc98_korean.encode_pc98_korean(
                    matched_kr,
                    var_token=var_token,
                    var_placeholder=var_placeholder,
                    keep_ascii=False,
                )
            )
            i += matched_len
            patched += 1
        else:
            in_cmd_buf.append(decoded_str[i])
            i += 1
    flush_cmd()
    return bytes(out), patched


def _patch_n3_block_hashed(
    blk: bytes,
    tm_words: list[bytes],
    sec_hashes: dict[str, str],
    glob_hashes: dict[str, str],
) -> tuple[bytes, int]:
    """Nooch 3 0xFF(...) 블록을 단방향 SHA-256 해시 테이블로 번역 치환."""
    out = bytearray()
    i = 0
    n = len(blk)
    patched = 0
    while i < n:
        if blk[i] == 0xFF and i + 1 < n and blk[i + 1] == 0x28:
            j = i + 2
            while j < n:
                b = blk[j]
                if b == 0x29:
                    break
                elif b == 0x7F and j + 1 < n:
                    j += 2 + blk[j + 1]
                elif b == 0x7E:
                    j += 2
                elif (0x81 <= b <= 0x9F) or (0xE0 <= b <= 0xFC):
                    j += 2
                else:
                    j += 1
            inner = blk[i + 2 : j]
            jp = nooch_patcher.decode_n3_text(inner, tm_words)
            h = _hfull(jp)
            kr = sec_hashes.get(h) or glob_hashes.get(h)
            if kr is not None:
                out += b"\xff(" + nooch_patcher.encode_n3_korean(kr) + b")"
                patched += 1
            else:
                out += blk[i : j + 1]
            i = j + 1
        else:
            out.append(blk[i])
            i += 1
    return bytes(out), patched


# ---------------------------------------------------------------------------
# 2. PC-98 디스크 이미지 파서 (.hdi, .nhd, .fdi, .hdm, .d88)
# ---------------------------------------------------------------------------
def _find_pc98_fat_offset(buf: bytes, hs: int, ss: int, sp: int, hd: int) -> int:
    """PC-98 NEC 파티션 테이블(32바이트 엔트리 × 16)에서 MS-DOS FAT 파티션 시작 오프셋 탐색."""
    cylbytes = ss * sp * hd
    pt_off = hs + ss
    # 1) 표준 32바이트 NEC 파티션 엔트리 스캔
    for i in range(16):
        e = buf[pt_off + i * 32 : pt_off + (i + 1) * 32]
        if len(e) < 32:
            break
        mid = e[0]
        if mid == 0:
            continue
        if (mid & 0x7F) in (0x10, 0x11, 0x20, 0x21):
            sc = struct.unpack_from("<H", e, 10)[0]
            sh = e[9]
            ssec = e[8]
            poff = hs + (sc * hd + sh) * sp * ss + ssec * ss
            if poff + 512 <= len(buf) and buf[poff] in (0xEB, 0xE9):
                return poff
    # 2) 폴백: 실린더 1 (표준 MS-DOS 6.20 HDI) 또는 파티션 없는 슈퍼플로피(hs)
    for cand in (hs + cylbytes, hs):
        if cand + 512 <= len(buf) and buf[cand] in (0xEB, 0xE9):
            bps = struct.unpack_from("<H", buf, cand + 11)[0]
            if bps in (256, 512, 1024, 2048):
                return cand
    raise ValueError("HDI/NHD 내부에서 PC-98 MS-DOS 파티션을 찾지 못했습니다.")


def parse_hdi_bytes(buf: bytes) -> tuple[list[dict], bytes]:
    """HDI 바이트 -> (파일/디렉터리 목록, 원본 HDI 바이트)"""
    if len(buf) < 4096 + 1024:
        raise ValueError("HDI 파일 크기가 너무 작습니다.")
    hs = struct.unpack_from("<I", buf, 8)[0]
    ss, sp, hd = struct.unpack_from("<3I", buf, 16)
    if hs < 512 or hs >= len(buf) or ss == 0 or sp == 0 or hd == 0:
        raise ValueError("유효한 HDI 헤더가 아닙니다.")
    poff = _find_pc98_fat_offset(buf, hs, ss, sp, hd)
    _, walk = build_hdi.read_fat_volume(buf, poff)
    return list(walk()), buf


def parse_nhd_bytes(buf: bytes) -> list[dict]:
    """T98-Next NHD 바이트 -> 파일/디렉터리 목록"""
    if len(buf) < 0x200 or not buf.startswith(b"T98HDDIMAGE.R0"):
        raise ValueError("유효한 NHD 이미지가 아닙니다.")
    hs = struct.unpack_from("<I", buf, 0x110)[0]
    cyl, hd, sp, ss = struct.unpack_from("<IHHH", buf, 0x114)
    poff = _find_pc98_fat_offset(buf, hs, ss, sp, hd)
    _, walk = build_hdi.read_fat_volume(buf, poff)
    return list(walk())


def parse_fdi_bytes(buf: bytes) -> list[dict]:
    """Anex86 FDI / raw HDM 바이트 -> FAT12 파일 목록"""
    if len(buf) < 4096:
        raise ValueError("FDI 파일이 너무 작습니다.")
    # raw HDM (1,261,568B = 1.25MB PC-98 2HD) 또는 4KB FDI 헤더 판별
    if len(buf) in (1261568, 1474560, 737280, 655360) and buf[0] in (0xEB, 0xE9):
        hs = 0
    else:
        hs = struct.unpack_from("<I", buf, 8)[0]
        if hs >= len(buf):
            raise ValueError("유효한 FDI 헤더가 아닙니다.")
    _, walk = build_hdi.read_fat_volume(buf, hs)
    return [f for f in walk() if f["kind"] == "F"]


def parse_d88_bytes(buf: bytes) -> list[dict]:
    """PC-98 D88/D98 플로피 이미지 -> 평탄화 FAT12 파일 목록"""
    if len(buf) < 0x2B0:
        raise ValueError("D88 파일이 너무 작습니다.")
    disk_size = struct.unpack_from("<I", buf, 0x1C)[0]
    if disk_size == 0 or disk_size > len(buf):
        disk_size = len(buf)
    trks = [struct.unpack_from("<I", buf, 0x20 + i * 4)[0] for i in range(164)]
    flat = bytearray()
    for t_off in trks:
        if t_off == 0 or t_off >= disk_size:
            continue
        p = t_off
        if p + 16 > disk_size:
            break
        nsec = struct.unpack_from("<H", buf, p + 4)[0]
        if nsec == 0 or nsec > 64:
            continue
        sectors = []
        for _ in range(nsec):
            if p + 16 > disk_size:
                break
            c, h, r, n, _, _, _, _, sz = struct.unpack_from("<BBBBBBBB5xH", buf, p)
            p += 16
            sectors.append((r, buf[p : p + sz]))
            p += sz
        sectors.sort(key=lambda x: x[0])
        for _, sdata in sectors:
            flat += sdata
    if len(flat) < 2048:
        raise ValueError("D88에서 섹터 데이터를 추출하지 못했습니다.")
    _, walk = build_hdi.read_fat_volume(bytes(flat), 0)
    return [f for f in walk() if f["kind"] == "F"]


# ---------------------------------------------------------------------------
# 3. 입력 수집 및 게임 자동 판별 (Nooch 1 / Nooch 2 / Nooch 3)
# ---------------------------------------------------------------------------
def _guess_disk_letter(disk_name: str, files: list[dict], game_num: int) -> str:
    """디스크 내부 마커 파일 또는 파일명에서 디스크 문자(A..G)를 정밀 판별."""
    names = {f["path"].upper().split("\\")[-1] for f in files}
    # 1) 내부 마커 우선
    for letter in "ABCDEFG":
        if f"{letter}DISK.DAT" in names or f"{letter}DISK.ENV" in names:
            return letter
    if game_num == 1:
        if "NOOCH.EXE" in names or "TEXT.MAP" in names:
            return "A"
    elif game_num == 2:
        if "NOOCH2.EXE" in names or "SYSTEM.MAC" in names:
            return "A"
    elif game_num == 3:
        if "SEEN_A.TXT" in names or "SYSTEM.MAC" in names:
            return "A"
        if "NK3.EXE" in names or "TEXTMAP.DAT" in names or "NSEL.DAT" in names:
            return "B"
        # Nooch 3 Disk C~G는 데이터/이미지 볼륨: 파일명에서 문자 추출
    # 2) 파일명 패턴 (예: Nooch3_C.fdi, Nooch 1 Disk B.fdi, nooch2d.fdi, Disk_3.fdi)
    stem = Path(disk_name).stem.upper()
    m = re.search(r"(?:DISK[ _-]?|FD[ _-]?|[ _-])([A-G])$", stem)
    if m:
        return m.group(1)
    m = re.search(r"([A-G])$", stem)
    if m:
        return m.group(1)
    m = re.search(r"(?:DISK[ _-]?|FD[ _-]?|[ _-])([1-7])$", stem)
    if m:
        return "ABCDEFG"[int(m.group(1)) - 1]
    return "A"


def _detect_game_from_filenames(names_upper: set[str]) -> int | None:
    basenames = {n.split("\\")[-1] for n in names_upper}
    if "NK3.EXE" in basenames or "SEEN_A.TXT" in basenames:
        return 3
    if "NOOCH2.EXE" in basenames or "BONDISP.EXE" in basenames or "SEEN001.TXT" in basenames:
        return 2
    if "NOOCH.EXE" in basenames or ("SEEN1.TXT" in basenames and "TEXT.MAP" in basenames):
        return 1
    return None


def _unique_out_path(base_dir: Path, filename: str) -> Path:
    p = base_dir / filename
    if not p.exists():
        return p
    stem = p.stem
    suf = p.suffix
    idx = 2
    while True:
        cand = base_dir / f"{stem}_{idx}{suf}"
        if not cand.exists():
            return cand
        idx += 1


# ---------------------------------------------------------------------------
# 4. 게임별 라이브 패치 로직 (HDI 입력 / 다중 FDI 입력 모두 지원)
# ---------------------------------------------------------------------------
def _patch_game_filemap(
    game_num: int,
    file_map: dict[str, bytes],
    bundle: PatchBundle,
    log: Callable[[str], None],
) -> tuple[dict[str, bytes], dict]:
    """게임의 파일 맵(대문자 상대경로 -> bytes)에서 교체/추가할 파일 딕셔너리 생성."""
    htbl = bundle.get_hash_table(game_num)
    sec_maps = htbl["sections"]
    global_map = htbl["global"]
    protag_kr = nooch_patcher.DEFAULT_PROTAG_KR  # "우메치요"
    replacements: dict[str, bytes] = {}

    if game_num == 1:
        # 경로 프리픽스 자동 감지 ("NOOCH\\" 또는 "")
        exe_key = next((k for k in file_map if k.endswith("\\NOOCH.EXE") or k == "NOOCH.EXE"), None)
        tm_key = next((k for k in file_map if k.endswith("\\TEXT.MAP") or k == "TEXT.MAP"), None)
        if not exe_key or not tm_key:
            raise ValueError("Nooch 1 필수 파일(NOOCH.EXE, TEXT.MAP)을 찾지 못했습니다.")
        pref = exe_key[: -len("NOOCH.EXE")]
        tm_data = file_map[tm_key]
        words1 = tm_data[2:].split(b"\n")

        log("  [Nooch 1] NOOCH.EXE 메뉴 65곳 + 2벌식 이름 입력기 + 폰트리스 GAIJI 엔진 패치 중...")
        exe1 = nooch_patcher.patch_nooch1_exe(file_map[exe_key])
        exe1 = hangul_name_patch.patch_nooch1_hangul_name(exe1)
        exe1 = gaiji_font_patch.patch_nooch1_gaiji(exe1)
        replacements[exe_key] = exe1

        replacements[f"{pref}TEXT.MAP"] = nooch_patcher._patch_n1_text_map_default_name(tm_data)
        torg_key = f"{pref}TEXT.ORG"
        if torg_key in file_map:
            replacements[torg_key] = nooch_patcher._patch_n1_text_map_default_name(file_map[torg_key])
        replacements[f"{pref}KRFONT16.DAT"] = bundle.krfont16
        for rel_k, fbytes in nooch_extra_translations.get_extra_hdi_files(1).items():
            sub = rel_k.split("\\", 1)[-1]
            replacements[f"{pref}{sub}"] = fbytes

        seen_keys = sorted(
            k for k in file_map
            if k.startswith(pref + "SEEN") and k.endswith(".TXT") and "\\ORIG\\" not in k
        )
        total_patched = 0
        for key in seen_keys:
            fname = key.split("\\")[-1]
            raw = file_map[key]
            i0 = raw.find(b"I0")
            if i0 < 0:
                continue
            hdr = raw[:i0]
            body_raw = raw[i0:]
            has_nul = body_raw.endswith(b"\x00")
            toks = n1_codec.decode(body_raw[:-1] if has_nul else body_raw, words1)
            parts = []
            for k, v in toks:
                if k == "raw":
                    parts.append(v.decode("cp932", errors="replace"))
                elif k == "dict":
                    parts.append("★★" if v == 1 else words1[v - 1].decode("cp932", errors="replace"))
                else:
                    parts.append(f"\x04{v:02x}")
            new_body, patched = _split_and_patch_text_stream_hashed(
                "".join(parts), sec_maps.get(fname, {}), global_map,
                var_placeholder="★★", var_token=b"\x01\x01", esc4_mode=True,
            )
            if has_nul:
                new_body += b"\x00"
            if len(new_body) > 62000:
                raise RuntimeError(f"Nooch 1 {fname} 크기 초과: {len(new_body)}B")
            replacements[key] = hdr + new_body
            total_patched += patched

        log(f"  [Nooch 1] SEEN {len(seen_keys)}개 / 대사 {total_patched:,}줄 패치 + 기본 이름 '{protag_kr}' 적용 완료")
        return replacements, {"scenes": len(seen_keys), "patched": total_patched}

    elif game_num == 2:
        exe_key = next((k for k in file_map if k.endswith("\\NOOCH2.EXE") or k == "NOOCH2.EXE"), None)
        mac_key = next((k for k in file_map if k.endswith("\\SYSTEM.MAC") or k == "SYSTEM.MAC"), None)
        if not exe_key or not mac_key:
            raise ValueError("Nooch 2 필수 파일(NOOCH2.EXE, SYSTEM.MAC)을 찾지 못했습니다.")
        pref = exe_key[: -len("NOOCH2.EXE")]
        mac_raw = file_map[mac_key]
        m_start = mac_raw.find(b"#MAP={")
        m_end = mac_raw.find(b"};", m_start)
        words2 = mac_raw[m_start:m_end].split(b"\r\n")[1:]
        if words2 and words2[-1] == b"":
            words2 = words2[:-1]

        log("  [Nooch 2] NOOCH2.EXE 메뉴/시스템 85곳 + 2벌식 이름 입력기 + 폰트리스 GAIJI 엔진 패치 중...")
        exe2 = nooch_patcher._patch_exe_table(file_map[exe_key], nooch_patcher.NOOCH2_EXE_PATCHES, "NOOCH2.EXE")
        exe2 = nooch_patcher._patch_exe_extra_table(exe2, nooch_extra_translations.NOOCH2_EXTRA_EXE_PATCHES, "NOOCH2.EXE(추가)")
        exe2 = hangul_name_patch.patch_nooch2_hangul_name(exe2)
        exe2 = gaiji_font_patch.patch_nooch2_gaiji(exe2)
        replacements[exe_key] = exe2
        replacements[f"{pref}NAME.DAT"] = pc98_korean.encode_pc98_korean(protag_kr)
        replacements[f"{pref}KRFONT16.DAT"] = bundle.krfont16
        for rel_k, fbytes in nooch_extra_translations.get_extra_hdi_files(1).items():
            sub = rel_k.split("\\", 1)[-1]
            replacements[f"{pref}{sub}"] = fbytes

        seen_keys = sorted(
            k for k in file_map
            if k.startswith(pref + "SEEN") and k.endswith(".TXT")
            and "\\ORIG\\" not in k and not k.endswith("SEEN200.TXT")
        )
        total_patched = 0
        for key in seen_keys:
            fname = key.split("\\")[-1]
            raw = file_map[key]
            i0 = raw.find(b"I0")
            if i0 < 0:
                continue
            hdr = raw[:i0]
            body_raw = raw[i0:]
            has_nul = body_raw.endswith(b"\x00")
            decoded_str = nooch_patcher.decode_n2_body(body_raw, words2)
            new_body, patched = _split_and_patch_text_stream_hashed(
                decoded_str, sec_maps.get(fname, {}), global_map,
                var_placeholder="＊", var_token=b"\x81\x96", esc4_mode=True,
            )
            if has_nul:
                new_body += b"\x00"
            if len(new_body) > 62000:
                raise RuntimeError(f"Nooch 2 {fname} 크기 초과: {len(new_body)}B")
            replacements[key] = hdr + new_body
            total_patched += patched

        log(f"  [Nooch 2] SEEN {len(seen_keys)}개 / 대사 {total_patched:,}줄 패치 + 기본 이름 '{protag_kr}' 적용 완료")
        return replacements, {"scenes": len(seen_keys), "patched": total_patched}

    elif game_num == 3:
        exe_key = next((k for k in file_map if k.endswith("\\NK3.EXE") or k == "NK3.EXE"), None)
        tm_key = next((k for k in file_map if k.endswith("\\TEXTMAP.DAT") or k == "TEXTMAP.DAT"), None)
        seen_key = next((k for k in file_map if k.endswith("\\SEEN_A.TXT") or k == "SEEN_A.TXT"), None)
        if not exe_key or not tm_key or not seen_key:
            raise ValueError("Nooch 3 필수 파일(NK3.EXE, SEEN_A.TXT, TEXTMAP.DAT)을 찾지 못했습니다.")

        # NOOCH3\\B\\NK3.EXE -> root_pref = "NOOCH3\\"
        b_dir = exe_key[: -len("NK3.EXE")]  # e.g. "NOOCH3\\B\\"
        a_dir = seen_key[: -len("SEEN_A.TXT")]  # e.g. "NOOCH3\\A\\"
        root_pref = b_dir[:-2] if b_dir.endswith("B\\") else ""

        tm_raw = file_map[tm_key]
        tm_cnt, _ = struct.unpack_from("<HH", tm_raw, 0)
        tm_words = []
        p = 4
        for _ in range(tm_cnt):
            ln = tm_raw[p]; p += 1
            tm_words.append(tm_raw[p : p + ln - 1])
            p += ln

        seen_a = file_map[seen_key]
        cnt = struct.unpack_from("<H", seen_a, 0)[0]
        ids = struct.unpack_from(f"<{cnt}H", seen_a, 2)
        offs = struct.unpack_from(f"<{cnt}I", seen_a, 2 + cnt * 2)
        base_off = 2 + cnt * 2 + cnt * 4

        log(f"  [Nooch 3] SEEN_A.TXT {cnt}개 씬 LZSS 번역·재압축 및 자가검증 중...")
        new_segs: list[bytes] = []
        total_patched = 0
        for sidx in range(cnt):
            o1 = base_off + offs[sidx]
            o2 = (base_off + offs[sidx + 1]) if sidx + 1 < cnt else len(seen_a)
            seg = seen_a[o1:o2]
            _, rl = struct.unpack_from("<HH", seg, 0)
            raw = nooch_patcher.lzss_decompress(seg[14:], rl)
            scene = nooch_patcher.parse_n3_scene(raw)
            sec_key = f"SEEN_A #{ids[sidx]:03d}"
            smap = sec_maps.get(sec_key, {})

            t_jp = scene["title"].strip(b"\x00").decode("cp932", errors="replace")
            t_h = _hfull(t_jp)
            t_kr = smap.get(t_h) or global_map.get(t_h)
            if t_kr:
                t_enc = nooch_patcher.encode_n3_korean(t_kr)[:28]
                pad_l = (30 - len(t_enc)) // 2
                pad_r = 30 - len(t_enc) - pad_l
                scene["title"] = (b"\x00" * pad_l) + t_enc + (b"\x00" * pad_r)
                total_patched += 1

            new_menus = []
            for m_raw in scene["menus"]:
                if m_raw == b"\x7c":
                    new_menus.append(m_raw)
                    continue
                m_jp = nooch_patcher.decode_n3_text(m_raw, tm_words)
                m_h = _hfull(m_jp)
                m_kr = smap.get(m_h) or global_map.get(m_h)
                if m_kr:
                    new_menus.append(nooch_patcher.encode_n3_korean(m_kr)[:40])
                    total_patched += 1
                else:
                    new_menus.append(m_raw)
            scene["menus"] = new_menus

            new_intros = []
            for blk in scene["intros"]:
                nb, cnt_p = _patch_n3_block_hashed(blk, tm_words, smap, global_map)
                new_intros.append(nb); total_patched += cnt_p
            scene["intros"] = new_intros

            new_events = []
            for blk in scene["events"]:
                nb, cnt_p = _patch_n3_block_hashed(blk, tm_words, smap, global_map)
                new_events.append(nb); total_patched += cnt_p
            scene["events"] = new_events

            new_raw = nooch_patcher.rebuild_n3_scene(scene)
            comp = nooch_patcher.lzss_compress(new_raw)
            assert nooch_patcher.lzss_decompress(comp, len(new_raw)) == new_raw, (
                f"LZSS round-trip mismatch at scene #{ids[sidx]}"
            )
            comp_total = 10 + len(comp)
            new_segs.append(struct.pack("<HHBBII", comp_total, len(new_raw), 0xFF, 0x02, comp_total - 1, len(new_raw)) + comp)

        out_seen_a = bytearray()
        out_seen_a += struct.pack("<H", cnt)
        out_seen_a += struct.pack(f"<{cnt}H", *ids)
        cur_off = 0
        new_offs = []
        for seg in new_segs:
            new_offs.append(cur_off); cur_off += len(seg)
        out_seen_a += struct.pack(f"<{cnt}I", *new_offs)
        for seg in new_segs:
            out_seen_a += seg

        log("  [Nooch 3] NK3.EXE 메뉴/시스템 43곳 + 2벌식 이름 입력기 + 폰트리스 GAIJI 엔진 패치 중...")
        exe3 = nooch_patcher._patch_exe_table(file_map[exe_key], nooch_patcher.NOOCH3_EXE_PATCHES, "NK3.EXE")
        exe3 = nooch_patcher._patch_exe_extra_table(exe3, nooch_extra_translations.NOOCH3_EXTRA_EXE_PATCHES, "NK3.EXE(추가)")
        exe3 = hangul_name_patch.patch_nooch3_hangul_name(exe3)
        exe3 = gaiji_font_patch.patch_nooch3_gaiji(exe3)

        replacements[seen_key] = bytes(out_seen_a)
        replacements[exe_key] = exe3
        replacements[f"{b_dir}NSEL.DAT"] = hangul_name_patch.build_nooch3_nsel_dat()
        replacements[f"{a_dir}NAME.DAT"] = pc98_korean.encode_pc98_korean(protag_kr) + b"\r\n\x1a"
        replacements[f"{root_pref}KRFONT16.DAT"] = bundle.krfont16
        for rel_k, fbytes in nooch_extra_translations.get_extra_hdi_files(3).items():
            sub = rel_k.split("\\")[-1]
            replacements[f"{b_dir}{sub}"] = fbytes

        log(f"  [Nooch 3] 씬 {cnt}개 LZSS 검증 100% / 대사 {total_patched:,}줄 + 기본 이름 '{protag_kr}' 적용 완료")
        return replacements, {"scenes": cnt, "patched": total_patched}

    raise ValueError(f"알 수 없는 게임 번호: {game_num}")


def _apply_replacements_to_tree(root: build_hdi.Node, replacements: dict[str, bytes]) -> None:
    """build_hdi.Node 트리에 교체/신규 파일을 반영."""
    norm = {k.replace("/", "\\").lstrip("\\").upper(): v for k, v in replacements.items()}
    done: set[str] = set()

    def walk_update(node: build_hdi.Node, prefix: str = ""):
        for c in node.children:
            rel = f"{prefix}{c.name}" if prefix else c.name
            if c.is_dir:
                walk_update(c, rel + "\\")
            else:
                key = rel.upper()
                if key in norm:
                    c.data = norm[key]
                    done.add(key)

    walk_update(root)
    for key, data in norm.items():
        if key in done:
            continue
        parts = key.split("\\")
        cur = root
        for dname in parts[:-1]:
            cur = cur.mkdir(dname)
        cur.add(build_hdi.Node(parts[-1], build_hdi.make_entry(parts[-1], 0x20, 0, len(data)), data))


def _tree_to_filemap(root: build_hdi.Node) -> dict[str, bytes]:
    fm: dict[str, bytes] = {}
    def walk(node: build_hdi.Node, prefix: str = ""):
        for c in node.children:
            rel = f"{prefix}{c.name}" if prefix else c.name
            if c.is_dir:
                walk(c, rel + "\\")
            else:
                fm[rel.upper()] = c.data
    walk(root)
    return fm


def _assemble_fdi_tree(game_num: int, disk_entries: list[tuple[str, list[dict]]], tpl) -> build_hdi.Node:
    """다중 FDI/D88 디스크 목록 [(disk_name, files), ...]을 부팅 가능 HDI 트리로 조립."""
    # 각 디스크에 문자(A..G) 부여 및 정렬
    labeled = []
    used_letters: set[str] = set()
    for dname, files in disk_entries:
        letter = _guess_disk_letter(dname, files, game_num)
        if letter in used_letters:
            for cand in "ABCDEFG":
                if cand not in used_letters:
                    letter = cand
                    break
        used_letters.add(letter)
        labeled.append((letter, files))
    labeled.sort(key=lambda x: x[0])

    if game_num == 1:
        root = build_hdi.base_root(
            tpl,
            "DEVICE=A:\\HIMEM.SYS\nDOS=HIGH,UMB\nFILES=20\nBUFFERS=20\n",
            "@ECHO OFF\nCD \\NOOCH\nPDT_DISP BON\nNA -o25 -f6\nNOOCH AAAAA\nCD \\\n",
        )
        g = root.mkdir("NOOCH")
        orig = None
        for letter, files in labeled:
            for f in files:
                n = f["path"].upper()
                if n in BOOT_KERNEL:
                    continue
                if n.startswith("PANIC"):
                    if orig is None:
                        orig = g.mkdir("ORIG")
                    orig.mkdir("DISK_" + letter).add(build_hdi.game_file(f))
                    if letter != "B":
                        continue
                g.add(build_hdi.game_file(f))
        return root

    elif game_num == 2:
        root = build_hdi.base_root(
            tpl,
            "DEVICE=A:\\HIMEM.SYS\nDOS=HIGH,UMB\nFILES=20\nBUFFERS=25\n",
            "@ECHO OFF\nNC2\n",
        )
        root.add(build_hdi.text_file(
            "NC2.BAT",
            "Echo off\nCd \\NOOCH2\nBondisp.exe\nNa -o25 -f6\nNooch2.Exe\nNa -r\nCd \\\n",
        ))
        g = root.mkdir("NOOCH2")
        seen: dict[str, tuple[str, dict]] = {}
        for letter, files in labeled:
            for f in files:
                n = f["path"].upper()
                if n in BOOT_KERNEL:
                    continue
                prev = seen.get(n)
                if prev and prev[1]["data"] != f["data"]:
                    g.mkdir("ORIG").mkdir("DISK_" + prev[0]).add(build_hdi.game_file(prev[1]))
                seen[n] = (letter, f)
                g.add(build_hdi.game_file(f))
        return root

    elif game_num == 3:
        menu = (
            "@ECHO OFF\nECHO \x1b*\nECHO \x1b[9;1H\n"
            "ECHO  [1] Nooch 3 MIDI (SC-55)\nECHO  [2] Nooch 3 FM\nECHO  [3] DOS\n"
            "A:\\BATKEY 0\n"
            "IF ERRORLEVEL 3 GOTO DOS\nIF ERRORLEVEL 2 GOTO FM\nIF ERRORLEVEL 1 GOTO MIDI\n"
            ":MIDI\nCD \\NOOCH3\nNC3MIDI\n"
            ":FM\nCD \\NOOCH3\nNOOCH3\n"
            ":DOS\nECHO \x1b*\n"
        )
        if not tpl.batkey:
            menu = "@ECHO OFF\nCD \\NOOCH3\nNOOCH3\n"
        root = build_hdi.base_root(
            tpl,
            "DEVICE=A:\\HIMEM.SYS\nDOS=HIGH,UMB\nFILES=30\nBUFFERS=15\n",
            menu,
            batkey=True,
        )
        g = root.mkdir("NOOCH3")
        for letter, files in labeled:
            d = g.mkdir(letter)
            for f in files:
                if f["path"].upper() in BOOT_KERNEL:
                    continue
                d.add(build_hdi.game_file(f))
                if letter == "B" and f["path"].upper().endswith(".BAT"):
                    g.add(build_hdi.game_file(f))
        g.children.sort(key=lambda c: (c.is_dir,))
        return root

    raise ValueError(f"Unsupported game {game_num}")


def _items_to_root(items: list[dict], tpl) -> build_hdi.Node:
    """HDI/NHD 내부 파일 리스트 -> build_hdi.Node 루트 트리."""
    root = build_hdi.Node("")
    sys_names = {"IO.SYS", "MSDOS.SYS", "COMMAND.COM", "HIMEM.SYS"}
    for f in tpl.sysfiles:
        root.add(build_hdi.Node(f["path"], f["entry"], f["data"]))
    for item in items:
        rel = item["path"]
        key = rel.upper()
        if item["kind"] == "D":
            cur = root
            for p in rel.split("\\"):
                cur = cur.mkdir(p)
            continue
        if "\\" not in rel and key in sys_names:
            continue
        parts = rel.split("\\")
        cur = root
        for dname in parts[:-1]:
            cur = cur.mkdir(dname)
        cur.add(build_hdi.Node(parts[-1], item["entry"], item["data"]))
    return root


# ---------------------------------------------------------------------------
# 5. 통합 패치 실행기 (HDI / NHD / 다중 FDI / D88 / ZIP / 폴더 지원)
# ---------------------------------------------------------------------------
def run_patch(
    input_paths: list[Path],
    out_dir: Path | None,
    log: Callable[[str], None],
    progress_cb: Callable[[int, str], None] | None = None,
) -> list[dict]:
    def step(pct: int, msg: str):
        log(msg)
        if progress_cb:
            progress_cb(pct, msg)

    target_game, app_title, target_label = get_app_info()
    step(5, f"[{app_title}] 패치 번들 로드 중...")
    bundle = PatchBundle()
    if bundle.target_game in (1, 2, 3):
        target_game = bundle.target_game
        target_label = f"Nooch {target_game}"

    # 1) 입력 확장: 단일 .fdi/.d88 선택 시 같은 폴더의 형제 플로피 자동 포함
    expanded: list[Path] = []
    seen_p: set[Path] = set()
    for p in input_paths:
        rp = p.resolve()
        if not rp.exists():
            raise FileNotFoundError(f"파일을 찾을 수 없습니다: {p}")
        if rp.is_file() and rp.suffix.lower() in FLOPPY_EXTS:
            sibs = sorted(x for x in rp.parent.iterdir() if x.is_file() and x.suffix.lower() in FLOPPY_EXTS)
            if len(sibs) > 64:
                raise ValueError("같은 폴더에 플로피 이미지가 너무 많습니다(64개 초과). 해당 게임 디스크만 별도 폴더에 모아 주세요.")
            for s in sibs:
                rs = s.resolve()
                if rs not in seen_p:
                    seen_p.add(rs); expanded.append(rs)
        elif rp.is_dir():
            for root_d, _, fnames in os.walk(rp):
                for fn in sorted(fnames):
                    fp = (Path(root_d) / fn).resolve()
                    if fp.suffix.lower() in (FLOPPY_EXTS | HDD_EXTS | ARCHIVE_EXTS):
                        if fp not in seen_p:
                            seen_p.add(fp); expanded.append(fp)
        else:
            if rp not in seen_p:
                seen_p.add(rp); expanded.append(rp)

    if not expanded:
        raise ValueError("처리할 HDI / FDI / D88 / ZIP 파일을 찾지 못했습니다.")

    # 2) 입력 파싱: HDD 이미지(각각 독립 잡) vs 플로피 디스크(그룹화)
    hdd_jobs: list[tuple[str, bytes, Path, str]] = []  # (name, data, default_out_dir, ext)
    floppy_blobs: list[tuple[str, list[dict], Path]] = []  # (name, files, parent_dir)

    def ingest_blob(name: str, data: bytes, parent_dir: Path, depth: int = 0):
        if depth > 3:
            return
        ext = Path(name).suffix.lower()
        if ext in ARCHIVE_EXTS:
            step(12, f"압축 파일 검사 중: {name}")
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                for info in zf.infolist():
                    if info.is_dir() or info.file_size > 128 * 1024 * 1024:
                        continue
                    sub_ext = Path(info.filename).suffix.lower()
                    if sub_ext in (HDD_EXTS | FLOPPY_EXTS | ARCHIVE_EXTS):
                        ingest_blob(Path(info.filename).name, zf.read(info.filename), parent_dir, depth + 1)
        elif ext in HDD_EXTS:
            hdd_jobs.append((name, data, parent_dir, ext))
        elif ext in FLOPPY_EXTS:
            step(15, f"플로피 이미지 읽는 중: {name}")
            files = parse_d88_bytes(data) if ext in (".d88", ".d98") else parse_fdi_bytes(data)
            floppy_blobs.append((name, files, parent_dir))

    for fp in expanded:
        ingest_blob(fp.name, fp.read_bytes(), fp.parent)

    results: list[dict] = []

    # 3) HDD(.hdi / .nhd) 잡 처리
    total_jobs = len(hdd_jobs) + (1 if floppy_blobs else 0)
    done_jobs = 0

    for name, data, def_out, ext in hdd_jobs:
        pct_base = 20 + int(70 * done_jobs / max(1, total_jobs))
        step(pct_base, f"디스크 이미지 분석 중: {name}")
        if ext == ".hdi":
            items, raw_hdi = parse_hdi_bytes(data)
            # 원본 HDI 템플릿(IPL/PBR/DOS) 우선 사용 (호환성 100%)
            import tempfile
            with tempfile.NamedTemporaryFile(suffix=".hdi", delete=False) as tf:
                tf.write(raw_hdi)
                tmp_hdi = tf.name
            try:
                tpl = build_hdi.Template(tmp_hdi)
            except Exception:
                tpl = CleanFat12Template(items)
            finally:
                try:
                    os.unlink(tmp_hdi)
                except OSError:
                    pass
        else:
            items = parse_nhd_bytes(data)
            tpl = _template_from_nhd(data, items)

        file_map = {x["path"].upper(): x["data"] for x in items if x["kind"] == "F"}
        game_num = _detect_game_from_filenames(set(file_map.keys()))
        if game_num is None:
            log(f"  [건너뜀] {target_label} 게임 파일이 감지되지 않음: {name}")
            done_jobs += 1
            continue
        if target_game is not None and game_num != target_game:
            raise ValueError(
                f"이 패처는 Nooch {target_game} 전용입니다.\n"
                f"입력하신 파일({name})은 Nooch {game_num}으로 감지되었습니다.\n"
                f"Nooch{game_num}_한글패처_{APP_VERSION}.exe 를 사용해 주세요."
            )

        step(pct_base + 10, f"Nooch {game_num} 감지됨 ({name}) — 한글 패치 적용 시작")
        repls, stats = _patch_game_filemap(game_num, file_map, bundle, log)
        root = _items_to_root(items, tpl)
        _apply_replacements_to_tree(root, repls)

        target_dir = out_dir or def_out
        target_dir.mkdir(parents=True, exist_ok=True)
        out_path = _unique_out_path(target_dir, f"Nooch {game_num}_한글판_{APP_VERSION}.hdi")
        step(pct_base + 50, f"부팅 가능 한글 HDI 생성 중: {out_path.name}")
        build_hdi.build_hdi(tpl, root, str(out_path), f"NOOCH{game_num}_KR", free_mb=2)
        sha = hashlib.sha256(out_path.read_bytes()).hexdigest()[:16]
        results.append({
            "game": game_num,
            "source": name,
            "out_path": out_path,
            "size": out_path.stat().st_size,
            "sha256": sha,
            "stats": stats,
        })
        log(f"  [완료] {out_path} ({out_path.stat().st_size / 1048576:.2f} MB, SHA256:{sha}...)")
        done_jobs += 1

    # 4) 다중 플로피(.fdi / .d88) 잡 처리 (게임별 자동 그룹핑 -> 단일 부팅 HDI 출력!)
    if floppy_blobs:
        # 폴더별 또는 전체 플로피에서 게임 판별
        by_parent: dict[Path, list[tuple[str, list[dict]]]] = {}
        for dname, files, pdir in floppy_blobs:
            by_parent.setdefault(pdir, []).append((dname, files))

        for pdir, disks in by_parent.items():
            all_names = {f["path"].upper() for _, flist in disks for f in flist}
            game_num = _detect_game_from_filenames(all_names)
            if game_num is None:
                log(f"  [건너뜀] {target_label} 플로피를 판별하지 못했습니다: {pdir}")
                continue
            if target_game is not None and game_num != target_game:
                raise ValueError(
                    f"이 패처는 Nooch {target_game} 전용입니다.\n"
                    f"입력하신 플로피({pdir.name})는 Nooch {game_num}으로 감지되었습니다.\n"
                    f"Nooch{game_num}_한글패처_{APP_VERSION}.exe 를 사용해 주세요."
                )
            step(35, f"Nooch {game_num} 플로피 {len(disks)}장 감지 -> 단일 HDI 조립 중...")
            all_disk_files = [f for _, flist in disks for f in flist]
            fdi_tpl = CleanFat12Template(all_disk_files)
            root = _assemble_fdi_tree(game_num, disks, fdi_tpl)
            file_map = _tree_to_filemap(root)
            repls, stats = _patch_game_filemap(game_num, file_map, bundle, log)
            _apply_replacements_to_tree(root, repls)

            target_dir = out_dir or pdir
            target_dir.mkdir(parents=True, exist_ok=True)
            out_path = _unique_out_path(target_dir, f"Nooch {game_num}_한글판_{APP_VERSION}.hdi")
            step(85, f"한글 HDI 생성 중: {out_path.name}")
            build_hdi.build_hdi(fdi_tpl, root, str(out_path), f"NOOCH{game_num}_KR", free_mb=2)
            sha = hashlib.sha256(out_path.read_bytes()).hexdigest()[:16]
            results.append({
                "game": game_num,
                "source": f"FD {len(disks)}장 ({pdir.name})",
                "out_path": out_path,
                "size": out_path.stat().st_size,
                "sha256": sha,
                "stats": stats,
            })
            log(f"  [완료] {out_path} ({out_path.stat().st_size / 1048576:.2f} MB, SHA256:{sha}...)")

    if not results:
        req_map = {
            1: "Nooch 1 원본 파일(NOOCH.EXE, SEEN1.TXT, TEXT.MAP)",
            2: "Nooch 2 원본 파일(NOOCH2.EXE, SEEN001.TXT, SYSTEM.MAC)",
            3: "Nooch 3 원본 파일(NK3.EXE, SEEN_A.TXT, TEXTMAP.DAT)",
        }
        req_desc = req_map.get(target_game, "Nooch 1 / 2 / 3 원본 파일(NOOCH.EXE / NOOCH2.EXE / NK3.EXE)")
        raise ValueError(
            f"지원하는 {req_desc}을 찾지 못했습니다.\n"
            "HDI 파일 또는 게임의 FDI 디스크 전 장을 함께 넣어 주세요."
        )

    step(100, f"모든 패치가 완료되었습니다! (총 {len(results)}개 HDI 생성)")
    return results


# ---------------------------------------------------------------------------
# 6. Tkinter + TkinterDnD2 GUI (제목 상단 v1.0 표기)
# ---------------------------------------------------------------------------
def launch_gui(initial_paths: list[str] | None = None):
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    target_game, app_title, target_label = get_app_info()

    has_dnd = False
    try:
        from tkinterdnd2 import DND_FILES, TkinterDnD
        root = TkinterDnD.Tk()
        has_dnd = True
    except Exception:
        root = tk.Tk()

    root.title(app_title)
    root.geometry("680x440")
    root.minsize(620, 400)
    root.configure(bg="#F4F6F9")

    # 상단 헤더 배너 (v1.0 명시)
    header = tk.Frame(root, bg="#1E293B", padx=18, pady=14)
    header.pack(fill="x")
    tk.Label(
        header,
        text=app_title,
        font=("Malgun Gothic", 15, "bold"),
        fg="#FFFFFF",
        bg="#1E293B",
        anchor="w",
    ).pack(fill="x")
    tk.Label(
        header,
        text="별도 폰트 파일 불필요 (PC-98 GAIJI 내장) · 2벌식 조합 이름 입력 · 기본 이름 '우메치요'",
        font=("Malgun Gothic", 9),
        fg="#CBD5E1",
        bg="#1E293B",
        anchor="w",
    ).pack(fill="x", pady=(3, 0))

    # 드롭 안내 존
    drop_frame = tk.Frame(root, bg="#E2E8F0", highlightbackground="#94A3B8", highlightthickness=1, padx=14, pady=12)
    drop_frame.pack(fill="x", padx=16, pady=(14, 8))
    drop_hint = (
        f"{target_label}의 HDI 파일, FDI 디스크(전 장), ZIP 또는 폴더를 여기에 끌어 놓으세요.\n"
        "※ 원본은 절대 변경하지 않으며, 폰트 설치가 필요 없는 부팅 가능 한글 HDI 1개를 새로 생성합니다."
        if has_dnd
        else f"아래 버튼으로 {target_label}의 HDI 파일, FDI 디스크(전 장), ZIP 또는 폴더를 선택하세요.\n"
             "※ 원본은 절대 변경하지 않으며, 폰트 설치가 필요 없는 부팅 가능 한글 HDI 1개를 새로 생성합니다."
    )
    tk.Label(
        drop_frame,
        text=drop_hint,
        font=("Malgun Gothic", 9),
        fg="#1E293B",
        bg="#E2E8F0",
        justify="center",
    ).pack()

    # 버튼 바
    btn_row = tk.Frame(root, bg="#F4F6F9")
    btn_row.pack(fill="x", padx=16, pady=(2, 8))

    btn_files = tk.Button(
        btn_row,
        text="파일 선택 (HDI / FDI / D88 / ZIP)",
        font=("Malgun Gothic", 10, "bold"),
        bg="#2563EB",
        fg="#FFFFFF",
        activebackground="#1D4ED8",
        activeforeground="#FFFFFF",
        relief="flat",
        padx=14,
        pady=6,
        cursor="hand2",
    )
    btn_files.pack(side="left", padx=(0, 8))

    btn_folder = tk.Button(
        btn_row,
        text="폴더 선택 (다중 FDI 폴더 등)",
        font=("Malgun Gothic", 10),
        bg="#334155",
        fg="#FFFFFF",
        activebackground="#1E293B",
        activeforeground="#FFFFFF",
        relief="flat",
        padx=14,
        pady=6,
        cursor="hand2",
    )
    btn_folder.pack(side="left")

    # 진행률 바
    prog_var = tk.IntVar(value=0)
    prog_bar = ttk.Progressbar(root, variable=prog_var, maximum=100, mode="determinate")
    prog_bar.pack(fill="x", padx=16, pady=(0, 6))

    # 로그 출력창
    log_frame = tk.Frame(root, bg="#F4F6F9")
    log_frame.pack(fill="both", expand=True, padx=16, pady=(0, 14))
    log_text = tk.Text(
        log_frame,
        wrap="word",
        font=("Malgun Gothic", 9),
        bg="#FFFFFF",
        fg="#0F172A",
        relief="solid",
        bd=1,
        padx=8,
        pady=8,
    )
    scroll = ttk.Scrollbar(log_frame, orient="vertical", command=log_text.yview)
    log_text.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    log_text.pack(side="left", fill="both", expand=True)

    def append_log(msg: str):
        log_text.configure(state="normal")
        log_text.insert("end", msg + "\n")
        log_text.see("end")
        log_text.configure(state="disabled")

    append_log(f"{app_title} 준비 완료.")
    append_log(f"지원 대상: {target_label} (.hdi, .nhd, .fdi 여러 장, .d88, .zip, 폴더)")
    append_log("※ 에뮬레이터(Neko Project II 등)에서 별도 한글 폰트(anex86.bmp) 설정 없이 바로 실행됩니다.")

    q: queue.Queue = queue.Queue()
    busy = {"flag": False}

    def set_buttons(enabled: bool):
        st = "normal" if enabled else "disabled"
        btn_files.configure(state=st)
        btn_folder.configure(state=st)

    def start_job(paths: list[str]):
        if busy["flag"] or not paths:
            return
        busy["flag"] = True
        set_buttons(False)
        prog_var.set(0)
        log_text.configure(state="normal")
        log_text.delete("1.0", "end")
        log_text.configure(state="disabled")

        def worker():
            try:
                res = run_patch(
                    [Path(p) for p in paths],
                    out_dir=None,
                    log=lambda s: q.put(("log", s)),
                    progress_cb=lambda pct, s: q.put(("prog", pct)),
                )
                q.put(("done", res))
            except Exception as e:
                q.put(("err", str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def on_pick_files():
        fs = filedialog.askopenfilenames(
            title=f"{app_title} - 원본 HDI / FDI / ZIP 선택",
            filetypes=[
                ("PC-98 이미지 / 압축 파일", "*.hdi *.nhd *.fdi *.d88 *.d98 *.hdm *.zip"),
                ("모든 파일", "*.*"),
            ],
        )
        if fs:
            start_job(list(fs))

    def on_pick_folder():
        d = filedialog.askdirectory(title=f"{app_title} - 게임 폴더 선택")
        if d:
            start_job([d])

    btn_files.configure(command=on_pick_files)
    btn_folder.configure(command=on_pick_folder)

    if has_dnd:
        def on_drop(event):
            paths = list(root.tk.splitlist(event.data))
            start_job(paths)
        root.drop_target_register(DND_FILES)
        root.dnd_bind("<<Drop>>", on_drop)

    def poll():
        try:
            while True:
                kind, payload = q.get_nowait()
                if kind == "log":
                    append_log(payload)
                elif kind == "prog":
                    prog_var.set(payload)
                elif kind == "done":
                    busy["flag"] = False
                    set_buttons(True)
                    prog_var.set(100)
                    lines = ["한글 패치가 완료되었습니다!\n(별도 폰트 파일 설치 없이 바로 실행 가능)\n"]
                    for r in payload:
                        lines.append(f"• Nooch {r['game']}: {r['out_path']}")
                    messagebox.showinfo(app_title, "\n".join(lines))
                elif kind == "err":
                    busy["flag"] = False
                    set_buttons(True)
                    append_log(f"\n[오류] {payload}")
                    messagebox.showerror(app_title, f"패치 중 오류가 발생했습니다.\n\n{payload}")
        except queue.Empty:
            pass
        root.after(80, poll)

    def on_close():
        if busy["flag"]:
            messagebox.showinfo(app_title, "패치가 진행 중입니다. 완료된 뒤 닫아 주세요.")
            return
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.after(80, poll)
    if initial_paths:
        root.after(200, lambda: start_job(initial_paths))
    root.mainloop()


# ---------------------------------------------------------------------------
# 7. 진입점 (GUI 기본 / --cli 자동화 테스트 지원)
# ---------------------------------------------------------------------------
def main():
    _, app_title, _ = get_app_info()
    ap = argparse.ArgumentParser(description=app_title)
    ap.add_argument("--cli", action="store_true", help="GUI 없이 명령줄에서 패치 실행")
    ap.add_argument("--out", type=Path, default=None, help="출력 폴더 지정 (CLI 모드)")
    ap.add_argument("--gui-check", action="store_true", help="GUI/DnD 초기화 자가검증 후 즉시 종료")
    ap.add_argument("inputs", nargs="*", help="입력 HDI / FDI / D88 / ZIP / 폴더 경로")
    args = ap.parse_args()

    if args.gui_check:
        import tkinter as tk
        try:
            from tkinterdnd2 import DND_FILES, TkinterDnD
            r = TkinterDnD.Tk()
            r.title(app_title)
            r.withdraw()
            r.drop_target_register(DND_FILES)
            r.update_idletasks()
            r.destroy()
            print(f"[GUI+DnD 검증 통과] {app_title}")
        except Exception as e:
            r = tk.Tk()
            r.title(app_title)
            r.withdraw()
            r.update_idletasks()
            r.destroy()
            print(f"[GUI 검증 통과 (DnD 미사용: {e})] {app_title}")
        return

    if args.cli:
        if not args.inputs:
            print("오류: --cli 모드에서는 입력 파일/폴더를 1개 이상 지정해야 합니다.", file=sys.stderr)
            sys.exit(2)
        try:
            run_patch([Path(p) for p in args.inputs], args.out, log=print)
        except Exception as e:
            print(f"[실패] {e}", file=sys.stderr)
            sys.exit(1)
        return

    launch_gui(args.inputs if args.inputs else None)


if __name__ == "__main__":
    main()
