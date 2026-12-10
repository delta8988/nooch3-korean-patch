#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
hangul_name_patch.py - Nooch 1 / 2 / 3 주인공 이름 조합식 한글 입력기 (2벌식 오토마타) 바이너리 패처

기능:
1. PC-98 공용 한글 폰트(`anex86.bmp` 및 `fonts/*.bmp`)의 완전 빈 영역 `JIS row 0x28`
   (`0x2821..0x2853` -> Shift-JIS `0x849F..0x84D1`)에 51종 한글 자모(초성 19 + 중성 21 + 겹받침 11)
   16x16 비트맵 글리프를 직접 그려 넣음 (기존 2,350자 한글 및 모든 기호 100% 보존).
2. Nooch 1(`NOOCH.EXE`), Nooch 2(`NOOCH2.EXE`), Nooch 3(`NK3.EXE` + `NSEL.DAT`)의
   15x17 이름 입력 키보드 격자를 [자음/겹받침/모음 조합키 + 자주 쓰는 완성형 한글 100자 + 영문/숫자 + ←/완]으로 교체.
3. 각 DOS MZ `.EXE`에 순수 16-bit x86 조합식 한글 오토마타 세그먼트(~14.6KB, KS X 1001 2,350자
   정방향/역방향 테이블 포함)를 안전하게 추가하고(SS 상향 + 재배치 엔트리 1개 추가),
   이름 입력 루틴에 연결:
   - 초성 + 중성 + 종성(겹받침 포함) 실시간 조합 (2,350자 전체 지원)
   - 복합 모음(`ㅗ+ㅏ=ㅘ`, `ㅜ+ㅓ=ㅝ`, `ㅡ+ㅣ=ㅢ` 등) 및 겹받침(`ㄹ+ㄱ=ㄺ` 등) 조합
   - 도깨비불 분리(`간+ㅏ=가나`, `닭+ㅣ=달기`)
   - 백스페이스(`←`) 단계별 분해(`닭->달->다->ㄷ->삭제`)
4. 내장 16-bit x86 에뮬레이터로 실제 생성된 기계어 바이트를 직접 실행하여 모든 조합 시나리오를 자가검증!

사용 예:
  python hangul_name_patch.py --self-test
  python hangul_name_patch.py --patch-fonts D:\\Nooch\\한글패치_결과
"""

import argparse
import struct
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import pc98_korean

# ---------------------------------------------------------------------------
# 1. 한글 자모 정의 (JIS row 0x28: 0x2821..0x2853 -> Shift-JIS 0x849F..0x84D1)
# ---------------------------------------------------------------------------
JAMO_CHO = list("ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ")  # idx 0..18  (SJIS 0x849F..0x84B1)
JAMO_JUNG = list("ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ")  # idx 19..39 (SJIS 0x84B2..0x84C6)
JAMO_DBL_JONG = list("ㄳㄵㄶㄺㄻㄼㄽㄾㄿㅀㅄ")  # idx 40..50 (SJIS 0x84C7..0x84D1)
ALL_JAMO = JAMO_CHO + JAMO_JUNG + JAMO_DBL_JONG  # 51 glyphs

JAMO_JIS_ROW = 0x28
JAMO_SJIS_MAP: dict[str, bytes] = {}
for _i, _ch in enumerate(ALL_JAMO):
    JAMO_SJIS_MAP[_ch] = pc98_korean.jis_to_sjis(JAMO_JIS_ROW, 0x21 + _i)

# 검증: 연속된 Shift-JIS 0x849F..0x84D1 확인
assert JAMO_SJIS_MAP["ㄱ"] == b"\x84\x9f"
assert JAMO_SJIS_MAP["ㅎ"] == b"\x84\xb1"
assert JAMO_SJIS_MAP["ㅏ"] == b"\x84\xb2"
assert JAMO_SJIS_MAP["ㅣ"] == b"\x84\xc6"
assert JAMO_SJIS_MAP["ㄳ"] == b"\x84\xc7"
assert JAMO_SJIS_MAP["ㅄ"] == b"\x84\xd1"

# 초성(0..18) 및 겹받침(40..50) -> 유니코드 종성 인덱스(1..27, 받침불가=0)
JONG_CHARS = [
    "", "ㄱ", "ㄲ", "ㄳ", "ㄴ", "ㄵ", "ㄶ", "ㄷ", "ㄹ", "ㄺ", "ㄻ", "ㄼ", "ㄽ", "ㄾ",
    "ㄿ", "ㅀ", "ㅁ", "ㅂ", "ㅄ", "ㅅ", "ㅆ", "ㅇ", "ㅈ", "ㅊ", "ㅋ", "ㅌ", "ㅍ", "ㅎ",
]
JONG_CHAR_TO_IDX = {c: i for i, c in enumerate(JONG_CHARS) if c}

# 16x16 도트 폰트(둥근모 스타일) 한글 자모 51자 픽셀 데이터 (각 문자열은 16x16 그리드, '#' = 검정 잉크)
_RAW_JAMO_12 = {
    "ㄱ": [
        "...........",
        ".#########.",
        ".#########.",
        "........##.",
        "........##.",
        "........##.",
        "........##.",
        "........##.",
        "........##.",
        "........##.",
        "........##.",
    ],
    "ㄲ": [
        "...........",
        ".####.####.",
        ".####.####.",
        "...##...##.",
        "...##...##.",
        "...##...##.",
        "...##...##.",
        "...##...##.",
        "...##...##.",
        "...##...##.",
        "...##...##.",
    ],
    "ㄴ": [
        "...........",
        ".##........",
        ".##........",
        ".##........",
        ".##........",
        ".##........",
        ".##........",
        ".##........",
        ".##........",
        ".#########.",
        ".#########.",
    ],
    "ㄷ": [
        "...........",
        ".#########.",
        ".#########.",
        ".##........",
        ".##........",
        ".##........",
        ".##........",
        ".##........",
        ".##........",
        ".#########.",
        ".#########.",
    ],
    "ㄸ": [
        "...........",
        ".####.####.",
        ".####.####.",
        ".##...##...",
        ".##...##...",
        ".##...##...",
        ".##...##...",
        ".##...##...",
        ".##...##...",
        ".####.####.",
        ".####.####.",
    ],
    "ㄹ": [
        "...........",
        ".#########.",
        ".#########.",
        "........##.",
        "........##.",
        ".#########.",
        ".#########.",
        ".##........",
        ".##........",
        ".#########.",
        ".#########.",
    ],
    "ㅁ": [
        "...........",
        ".#########.",
        ".#########.",
        ".##.....##.",
        ".##.....##.",
        ".##.....##.",
        ".##.....##.",
        ".##.....##.",
        ".##.....##.",
        ".#########.",
        ".#########.",
    ],
    "ㅂ": [
        "...........",
        ".##.....##.",
        ".##.....##.",
        ".##.....##.",
        ".##.....##.",
        ".#########.",
        ".#########.",
        ".##.....##.",
        ".##.....##.",
        ".#########.",
        ".#########.",
    ],
    "ㅃ": [
        "...........",
        ".#..#.#..#.",
        ".#..#.#..#.",
        ".#..#.#..#.",
        ".#..#.#..#.",
        ".####.####.",
        ".#..#.#..#.",
        ".#..#.#..#.",
        ".#..#.#..#.",
        ".####.####.",
        ".####.####.",
    ],
    "ㅅ": [
        "...........",
        "....###....",
        "....###....",
        "....###....",
        "...##.##...",
        "...##.##...",
        "..##...##..",
        "..##...##..",
        ".##.....##.",
        ".##.....##.",
        "##.......##",
    ],
    "ㅆ": [
        "...........",
        "..##...##..",
        "..##...##..",
        "..##...##..",
        ".####.####.",
        ".#..#.#..#.",
        ".#..#.#..#.",
        "##..###..##",
        "##..###..##",
        "##...#...##",
        "##.......##",
    ],
    "ㅇ": [
        "...........",
        "...#####...",
        "..#######..",
        ".##.....##.",
        ".##.....##.",
        ".##.....##.",
        ".##.....##.",
        ".##.....##.",
        "..#######..",
        "...#####...",
        "...........",
    ],
    "ㅈ": [
        "...........",
        ".#########.",
        ".#########.",
        "....###....",
        "...##.##...",
        "...##.##...",
        "..##...##..",
        "..##...##..",
        ".##.....##.",
        ".##.....##.",
        "##.......##",
    ],
    "ㅉ": [
        "...........",
        ".####.####.",
        ".####.####.",
        "..##...##..",
        ".####.####.",
        ".#..#.#..#.",
        ".#..#.#..#.",
        "##..###..##",
        "##..###..##",
        "##.......##",
        "##.......##",
    ],
    "ㅊ": [
        "....###....",
        "....###....",
        ".#########.",
        ".#########.",
        "....###....",
        "...##.##...",
        "..##...##..",
        "..##...##..",
        ".##.....##.",
        ".##.....##.",
        "##.......##",
    ],
    "ㅋ": [
        "...........",
        ".#########.",
        ".#########.",
        "........##.",
        "........##.",
        ".#########.",
        ".#########.",
        "........##.",
        "........##.",
        "........##.",
        "........##.",
    ],
    "ㅌ": [
        "...........",
        ".#########.",
        ".#########.",
        ".##........",
        ".##........",
        ".#########.",
        ".#########.",
        ".##........",
        ".##........",
        ".#########.",
        ".#########.",
    ],
    "ㅍ": [
        "...........",
        ".#########.",
        ".#########.",
        "..##...##..",
        "..##...##..",
        "..##...##..",
        "..##...##..",
        "..##...##..",
        "..##...##..",
        ".#########.",
        ".#########.",
    ],
    "ㅎ": [
        "....###....",
        "....###....",
        ".#########.",
        ".#########.",
        "...........",
        "...#####...",
        "..##...##..",
        "..##...##..",
        "..##...##..",
        "...#####...",
        "...........",
    ],
    "ㅏ": [
        "....##.....",
        "....##.....",
        "....##.....",
        "....##.....",
        "....######.",
        "....######.",
        "....##.....",
        "....##.....",
        "....##.....",
        "....##.....",
        "....##.....",
    ],
    "ㅐ": [
        "...##...##.",
        "...##...##.",
        "...##...##.",
        "...##...##.",
        "...#######.",
        "...#######.",
        "...##...##.",
        "...##...##.",
        "...##...##.",
        "...##...##.",
        "...##...##.",
    ],
    "ㅑ": [
        "....##.....",
        "....##.....",
        "....######.",
        "....######.",
        "....##.....",
        "....##.....",
        "....######.",
        "....######.",
        "....##.....",
        "....##.....",
        "....##.....",
    ],
    "ㅒ": [
        "...##...##.",
        "...##...##.",
        "...#######.",
        "...#######.",
        "...##...##.",
        "...##...##.",
        "...#######.",
        "...#######.",
        "...##...##.",
        "...##...##.",
        "...##...##.",
    ],
    "ㅓ": [
        ".....##....",
        ".....##....",
        ".....##....",
        ".....##....",
        ".######....",
        ".######....",
        ".....##....",
        ".....##....",
        ".....##....",
        ".....##....",
        ".....##....",
    ],
    "ㅔ": [
        "....##..##.",
        "....##..##.",
        "....##..##.",
        "....##..##.",
        ".#####..##.",
        ".#####..##.",
        "....##..##.",
        "....##..##.",
        "....##..##.",
        "....##..##.",
        "....##..##.",
    ],
    "ㅕ": [
        ".....##....",
        ".....##....",
        ".######....",
        ".######....",
        ".....##....",
        ".....##....",
        ".######....",
        ".######....",
        ".....##....",
        ".....##....",
        ".....##....",
    ],
    "ㅖ": [
        "....##..##.",
        "....##..##.",
        ".#####..##.",
        ".#####..##.",
        "....##..##.",
        "....##..##.",
        ".#####..##.",
        ".#####..##.",
        "....##..##.",
        "....##..##.",
        "....##..##.",
    ],
    "ㅗ": [
        "...........",
        "...........",
        "....###....",
        "....###....",
        "....###....",
        "....###....",
        "###########",
        "###########",
        "...........",
        "...........",
        "...........",
    ],
    "ㅘ": [
        ".......##..",
        "...##..##..",
        "...##..##..",
        "...##..##..",
        "######.####",
        "######.####",
        ".......##..",
        ".......##..",
        ".......##..",
        ".......##..",
        ".......##..",
    ],
    "ㅙ": [
        "......#..#.",
        "..##..#..#.",
        "..##..#..#.",
        "..##..#..#.",
        "#####.####.",
        "#####.####.",
        "......#..#.",
        "......#..#.",
        "......#..#.",
        "......#..#.",
        "......#..#.",
    ],
    "ㅚ": [
        "........##.",
        "...##...##.",
        "...##...##.",
        "...##...##.",
        "#######.##.",
        "#######.##.",
        "........##.",
        "........##.",
        "........##.",
        "........##.",
        "........##.",
    ],
    "ㅛ": [
        "...........",
        "...........",
        "..##...##..",
        "..##...##..",
        "..##...##..",
        "..##...##..",
        "###########",
        "###########",
        "...........",
        "...........",
        "...........",
    ],
    "ㅜ": [
        "...........",
        "...........",
        "...........",
        "###########",
        "###########",
        "....###....",
        "....###....",
        "....###....",
        "....###....",
        "...........",
        "...........",
    ],
    "ㅝ": [
        "........##.",
        "........##.",
        "#######.##.",
        "#######.##.",
        "...##...##.",
        "...##.####.",
        "...##.####.",
        "...##...##.",
        "........##.",
        "........##.",
        "........##.",
    ],
    "ㅞ": [
        "......#..#.",
        "......#..#.",
        "#####.#..#.",
        "#####.#..#.",
        "..##..#..#.",
        "..##.###.#.",
        "..##.###.#.",
        "..##..#..#.",
        "......#..#.",
        "......#..#.",
        "......#..#.",
    ],
    "ㅟ": [
        "........##.",
        "........##.",
        "#######.##.",
        "#######.##.",
        "...##...##.",
        "...##...##.",
        "...##...##.",
        "...##...##.",
        "........##.",
        "........##.",
        "........##.",
    ],
    "ㅠ": [
        "...........",
        "...........",
        "...........",
        "###########",
        "###########",
        "..##...##..",
        "..##...##..",
        "..##...##..",
        "..##...##..",
        "...........",
        "...........",
    ],
    "ㅡ": [
        "...........",
        "...........",
        "...........",
        "...........",
        "###########",
        "###########",
        "...........",
        "...........",
        "...........",
        "...........",
        "...........",
    ],
    "ㅢ": [
        "........##.",
        "........##.",
        "........##.",
        "........##.",
        "#######.##.",
        "#######.##.",
        "........##.",
        "........##.",
        "........##.",
        "........##.",
        "........##.",
    ],
    "ㅣ": [
        "....###....",
        "....###....",
        "....###....",
        "....###....",
        "....###....",
        "....###....",
        "....###....",
        "....###....",
        "....###....",
        "....###....",
        "....###....",
    ],
}

# 겹받침 11종은 좌/우 소형 조합 5x11 + 1px + 5x11 로 깔끔하게 생성
_MINI_5 = {
    "ㄱ": ["#####", "....#", "....#", "....#", "....#", "....#", "....#", "....#", "....#"],
    "ㄴ": ["#....", "#....", "#....", "#....", "#....", "#....", "#....", "#....", "#####"],
    "ㄹ": ["#####", "....#", "....#", "....#", "#####", "#....", "#....", "#....", "#####"],
    "ㅁ": ["#####", "#...#", "#...#", "#...#", "#...#", "#...#", "#...#", "#...#", "#####"],
    "ㅂ": ["#...#", "#...#", "#...#", "#...#", "#####", "#...#", "#...#", "#...#", "#####"],
    "ㅅ": ["..#..", "..#..", "..#..", ".#.#.", ".#.#.", "#...#", "#...#", "#...#", "#...#"],
    "ㅈ": ["#####", "..#..", "..#..", ".#.#.", ".#.#.", "#...#", "#...#", "#...#", "#...#"],
    "ㅌ": ["#####", "#....", "#....", "#....", "#####", "#....", "#....", "#....", "#####"],
    "ㅍ": ["#####", ".#.#.", ".#.#.", ".#.#.", ".#.#.", ".#.#.", ".#.#.", ".#.#.", "#####"],
    "ㅎ": ["..#..", "#####", ".....", ".###.", "#...#", "#...#", "#...#", ".###.", "....."],
}
_DBL_PARTS = {
    "ㄳ": ("ㄱ", "ㅅ"), "ㄵ": ("ㄴ", "ㅈ"), "ㄶ": ("ㄴ", "ㅎ"),
    "ㄺ": ("ㄹ", "ㄱ"), "ㄻ": ("ㄹ", "ㅁ"), "ㄼ": ("ㄹ", "ㅂ"),
    "ㄽ": ("ㄹ", "ㅅ"), "ㄾ": ("ㄹ", "ㅌ"), "ㄿ": ("ㄹ", "ㅍ"),
    "ㅀ": ("ㄹ", "ㅎ"), "ㅄ": ("ㅂ", "ㅅ"),
}


def _glyph_16x16(ch: str) -> list[int]:
    """문자 ch의 16x16 비트맵을 16개 uint16 리스트(1=잉크)로 반환"""
    rows = [0] * 16
    if ch in _RAW_JAMO_12:
        pat = _RAW_JAMO_12[ch]
        top = 2
        left = 2
        for dy, line in enumerate(pat):
            bits = 0
            for dx, c in enumerate(line):
                if c == "#":
                    bits |= 1 << (15 - (left + dx))
            rows[top + dy] = bits
    elif ch in _DBL_PARTS:
        a, b = _DBL_PARTS[ch]
        pa, pb = _MINI_5[a], _MINI_5[b]
        top = 3
        for dy in range(9):
            line = pa[dy] + "." + pb[dy]  # 11px wide
            bits = 0
            for dx, c in enumerate(line):
                if c == "#":
                    bits |= 1 << (15 - (2 + dx))
            rows[top + dy] = bits
    return rows


def patch_font_bmp_with_jamo(bmp_path: Path) -> None:
    """anex86.bmp(2048x2048 1bpp)의 빈 JIS 0x28 행에 한글 자모 51자 글리프 기록"""
    data = bytearray(bmp_path.read_bytes())
    off = struct.unpack_from("<I", data, 10)[0]
    bw, bh = struct.unpack_from("<ii", data, 18)
    assert bw == 2048 and bh == 2048, f"예상치 못한 폰트 크기: {bw}x{bh}"
    stride = bw // 8
    gx = JAMO_JIS_ROW - 0x20  # 0x08

    for idx, ch in enumerate(ALL_JAMO):
        j2 = 0x21 + idx
        glyph = _glyph_16x16(ch)
        for dy in range(16):
            y = j2 * 16 + dy
            img_y = bh - 1 - y
            bo = off + img_y * stride + gx * 2
            # anex86.bmp: 0=검정(잉크), 1=흰색(배경) -> invert
            word = (~glyph[dy]) & 0xFFFF
            data[bo] = (word >> 8) & 0xFF
            data[bo + 1] = word & 0xFF

    bmp_path.write_bytes(data)


# ---------------------------------------------------------------------------
# 2. 한글 이름 입력 15x17 키보드 격자 (자모 조합 + 자주 쓰는 완성형 한글 + 영문/숫자)
# ---------------------------------------------------------------------------
KEYBOARD_ROWS_15: list[list[str]] = [
    list("ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌ"),
    list("ㅍㅎㄳㄵㄶㄺㄻㄼㄽㄾㄿㅀㅄ　　　　"),
    list("ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟ"),
    list("ㅠㅡㅢㅣ　　　　　　　　　　　　　"),
    list("가나다라마바사아자차카타파하김이박"),
    list("최정강조윤장임한오서신권황안송유홍"),
    list("민현준지수연진영우도시하예주은채린"),
    list("성호승재경철석원태규훈기혁용빈율별"),
    list("아인선희미혜정란리나라솔봄빛꽃달하"),
    list("누크피릴샤미레도클마들렌길버트　　"),
    list("ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱ"),
    list("ＲＳＴＵＶＷＸＹＺ！♂♀☆★○●◎"),
    list("ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑ"),
    list("ｒｓｔｕｖｗｘｙｚ◇◆□■△▲▽▼"),
    list("０１２３４５６７８９　　　　　←완"),
]


def encode_grid_cell(ch: str) -> bytes:
    if ch in JAMO_SJIS_MAP:
        return JAMO_SJIS_MAP[ch]
    if ch == "←":
        return "←".encode("cp932")  # 0x81A9
    return pc98_korean.encode_char_pc98(ch, keep_ascii=False)


def build_grid_row_bytes(row_chars: list[str], with_crlf: bool) -> bytes:
    assert len(row_chars) == 17
    parts = [encode_grid_cell(c) for c in row_chars]
    assert all(len(p) == 2 for p in parts), [len(p) for p in parts]
    raw = b" ".join(parts)  # 17*2 + 16 = 50 bytes
    if with_crlf:
        raw += b"\r\n"  # 52 bytes
    return raw


# ---------------------------------------------------------------------------
# 3. KS X 1001 정방향/역방향 조회 테이블 & 조합 규칙 테이블 생성
# ---------------------------------------------------------------------------
def build_ks_tables():
    """
    KS_FWD: sorted list of (key: u16, sjis_le: u16) for all 2,350 KS X 1001 Hangul syllables
      key = (cho << 10) | (jung << 5) | jong   (cho:0..18, jung:0..20, jong:0..27)
      sjis_le = s1 | (s2 << 8)  (so mov [es:bx], ax writes s1 at [bx], s2 at [bx+1]!)
    KS_REV: 25 * 94 = 2,350 u16 entries indexed by (j1 - 0x30) * 94 + (j2 - 0x21)
      stores key (0xFFFF if invalid)
    """
    fwd = []
    rev = [0xFFFF] * (25 * 94)

    for j1 in range(0x30, 0x49):  # EUC-KR 0xB0..0xC8
        for j2 in range(0x21, 0x7F):  # EUC-KR 0xA1..0xFE
            euc = bytes([j1 | 0x80, j2 | 0x80])
            try:
                ch = euc.decode("euc-kr")
            except UnicodeDecodeError:
                continue
            if len(ch) != 1 or not ("\uAC00" <= ch <= "\uD7A3"):
                continue
            s_idx = ord(ch) - 0xAC00
            cho = s_idx // 588
            jung = (s_idx % 588) // 28
            jong = s_idx % 28
            key = (cho << 10) | (jung << 5) | jong
            sjis = pc98_korean.jis_to_sjis(j1, j2)
            sjis_le = sjis[0] | (sjis[1] << 8)
            fwd.append((key, sjis_le))
            rev[(j1 - 0x30) * 94 + (j2 - 0x21)] = key

    fwd.sort(key=lambda x: x[0])
    assert len(fwd) == 2350
    return fwd, rev


# 조합 규칙 상수
# JAMO_TO_JONG: idx 0..50 -> jong (0..27), 모음(19..39) 및 ㄸ/ㅃ/ㅉ는 0
JAMO_TO_JONG = bytes(JONG_CHAR_TO_IDX.get(c, 0) for c in ALL_JAMO)

# JUNG_COMB: (j1, j2) -> combined_jung
JUNG_COMB_LIST = [
    (8, 0, 9),    # ㅗ + ㅏ = ㅘ
    (8, 1, 10),   # ㅗ + ㅐ = ㅙ
    (8, 20, 11),  # ㅗ + ㅣ = ㅚ
    (13, 4, 14),  # ㅜ + ㅓ = ㅝ
    (13, 5, 15),  # ㅜ + ㅔ = ㅞ
    (13, 20, 16), # ㅜ + ㅣ = ㅟ
    (18, 20, 19), # ㅡ + ㅣ = ㅢ
]

# JUNG_SPLIT[21]: 복합 모음 -> 기본 모음 (단모음=0xFF)
JUNG_SPLIT = [0xFF] * 21
for _j1, _j2, _jc in JUNG_COMB_LIST:
    JUNG_SPLIT[_jc] = _j1

# JONG_COMB: (jong1, jong2) -> combined_jong
JONG_COMB_LIST = [
    (1, 19, 3),   # ㄱ + ㅅ = ㄳ
    (4, 22, 5),   # ㄴ + ㅈ = ㄵ
    (4, 27, 6),   # ㄴ + ㅎ = ㄶ
    (8, 1, 9),    # ㄹ + ㄱ = ㄺ
    (8, 16, 10),  # ㄹ + ㅁ = ㄻ
    (8, 17, 11),  # ㄹ + ㅂ = ㄼ
    (8, 19, 12),  # ㄹ + ㅅ = ㄽ
    (8, 25, 13),  # ㄹ + ㅌ = ㄾ
    (8, 26, 14),  # ㄹ + ㅍ = ㄿ
    (8, 27, 15),  # ㄹ + ㅎ = ㅀ
    (17, 19, 18), # ㅂ + ㅅ = ㅄ
]

# JONG_SPLIT[28]: 각 jong(0..27) -> (rem_jong, next_cho_idx)
# 단일 받침은 (0, 해당 초성), 겹받침은 (앞 받침, 뒷 초성)
CHO_CHAR_TO_IDX = {c: i for i, c in enumerate(JAMO_CHO)}
JONG_SPLIT_REM = [0] * 28
JONG_SPLIT_CHO = [0] * 28
for _ji in range(1, 28):
    _jc = JONG_CHARS[_ji]
    if _jc in CHO_CHAR_TO_IDX:
        JONG_SPLIT_REM[_ji] = 0
        JONG_SPLIT_CHO[_ji] = CHO_CHAR_TO_IDX[_jc]
for _j1, _j2, _jc in JONG_COMB_LIST:
    JONG_SPLIT_REM[_jc] = _j1
    JONG_SPLIT_CHO[_jc] = CHO_CHAR_TO_IDX[JONG_CHARS[_j2]]


# ---------------------------------------------------------------------------
# 4. 미니 16-bit x86 어셈블러 + 조합식 한글 오토마타 세그먼트 빌더
# ---------------------------------------------------------------------------
class Asm16:
    """레이블 자동 해결을 지원하는 경량 16-bit x86 머신코드 빌더"""

    def __init__(self):
        self.buf = bytearray()
        self.labels: dict[str, int] = {}
        self.fixups: list[tuple[int, str, str]] = []  # (pos, label, kind: 'rel8'|'rel16'|'abs16')

    def here(self) -> int:
        return len(self.buf)

    def label(self, name: str):
        assert name not in self.labels, f"duplicate label {name}"
        self.labels[name] = len(self.buf)

    def db(self, *vals: int):
        for v in vals:
            self.buf.append(v & 0xFF)

    def dw(self, *vals: int):
        for v in vals:
            self.buf += struct.pack("<H", v & 0xFFFF)

    def raw(self, b: bytes):
        self.buf += b

    def rel8(self, opcode: int, target: str):
        self.db(opcode)
        self.fixups.append((len(self.buf), target, "rel8"))
        self.db(0)

    def jmp(self, target: str):
        self.db(0xE9)
        self.fixups.append((len(self.buf), target, "rel16"))
        self.dw(0)

    def call(self, target: str):
        self.db(0xE8)
        self.fixups.append((len(self.buf), target, "rel16"))
        self.dw(0)

    def jcc16(self, cc_byte: int, target: str):
        # 8086 호환(NO 386 0F 8x!): 반대 조건 rel8(+3) + jmp near rel16!
        self.db(cc_byte ^ 1, 3, 0xE9)
        self.fixups.append((len(self.buf), target, "rel16"))
        self.dw(0)

    def mov_r16_lbl(self, reg_opcode: int, target: str):
        # reg_opcode: 0xB8=ax, 0xBB=bx, 0xBE=si, 0xBF=di, 0xBA=dx, 0xB9=cx
        self.db(reg_opcode)
        self.fixups.append((len(self.buf), target, "abs16"))
        self.dw(0)

    def align16(self):
        while len(self.buf) & 15:
            self.db(0)

    def finalize(self) -> bytes:
        for pos, target, kind in self.fixups:
            addr = self.labels[target]
            if kind == "rel8":
                delta = addr - (pos + 1)
                assert -128 <= delta <= 127, f"rel8 overflow to {target}: {delta}"
                self.buf[pos] = delta & 0xFF
            elif kind == "rel16":
                delta = (addr - (pos + 2)) & 0xFFFF
                struct.pack_into("<H", self.buf, pos, delta)
            elif kind == "abs16":
                struct.pack_into("<H", self.buf, pos, addr & 0xFFFF)
        return bytes(self.buf)


def build_hangul_segment() -> bytes:
    """순수 8086/186 16-bit 조합식 한글 오토마타 세그먼트 생성.

    호출 규약 (offset 0x0000, FAR CALL):
      호출 전:
        push buf_seg       ; [bp+6] (원래 스택 기준 retf 2로 정리)
        BX = buf_off       ; 이름 버퍼 시작 오프셋
        SI = cur_len       ; 현재 바이트 길이 (짝수: 0, 2, 4, ...)
        CX = max_len       ; 최대 바이트 길이 (N1=16, N2=20, N3=12)
        AX = 0 이면 백스페이스(←), 0이 아니면 일반 입력(새 2바이트가 buf_seg:[BX+SI]에 존재)
      반환:
        SI = 갱신된 바이트 길이
        나머지 레지스터(AX, BX, CX, DX, DI, BP, DS, ES) 및 플래그 방향 보존
        retf 2 로 호출자가 push한 buf_seg 자동 제거
    """
    fwd, rev = build_ks_tables()
    a = Asm16()

    # ----- 스택 프레임 설정 (진입 후: [bp+0]=old_bp, [bp+2]=ret_ip, [bp+4]=ret_cs, [bp+6]=buf_seg) -----
    # 지역 변수(스택):
    #   [bp-2]  = buf_off (BX)
    #   [bp-4]  = max_len (CX)
    #   [bp-6]  = new_char (u16: al=s1, ah=s2)
    #   [bp-8]  = prev_cho (u16)
    #   [bp-10] = prev_jung (u16)
    #   [bp-12] = prev_jong (u16)
    #   [bp-14] = tmp_v / tmp_jong (u16)
    a.label("hangul_step")
    a.db(0x55, 0x89, 0xE5)              # push bp; mov bp, sp
    a.db(0x83, 0xEC, 0x10)              # sub sp, 16
    a.db(0x50, 0x53, 0x51, 0x52, 0x57, 0x1E, 0x06)  # push ax, bx, cx, dx, di, ds, es

    # DS = CS (테이블 접근용), ES = [bp+6] (버퍼 세그먼트)
    a.db(0x0E, 0x1F)                    # push cs; pop ds
    a.db(0x8E, 0x46, 0x06)              # mov es, [bp+6]
    a.db(0x89, 0x5E, 0xFE)              # mov [bp-2], bx  (buf_off)
    a.db(0x89, 0x4E, 0xFC)              # mov [bp-4], cx  (max_len)

    # AX == 0 이면 백스페이스 처리로 분기
    a.db(0x09, 0xC0)                    # or ax, ax
    a.jcc16(0x74, "do_backspace")       # je do_backspace

    # ---------- 일반 문자 입력 ----------
    # new_char = ES:[BX + SI]
    a.db(0x8B, 0x7E, 0xFE)              # mov di, [bp-2]
    a.db(0x01, 0xF7)                    # add di, si
    a.db(0x26, 0x8B, 0x05)              # mov ax, es:[di]  (al=s1, ah=s2)
    a.db(0x89, 0x46, 0xFA)              # mov [bp-6], ax

    # 한글 자모 범위 체크: al == 0x84 && 0x9F <= ah <= 0xD1
    a.db(0x3C, 0x84)                    # cmp al, 0x84
    a.jcc16(0x75, "append_plain")       # jne append_plain
    a.db(0x80, 0xFC, 0x9F)              # cmp ah, 0x9F
    a.jcc16(0x72, "append_plain")       # jb append_plain
    a.db(0x80, 0xFC, 0xD1)              # cmp ah, 0xD1
    a.jcc16(0x77, "append_plain")       # ja append_plain

    # 자모 인덱스 계산: al = ah - 0x9F (0..50)
    a.db(0x88, 0xE0)                    # mov al, ah
    a.db(0x2C, 0x9F)                    # sub al, 0x9F
    a.db(0x30, 0xE4)                    # xor ah, ah
    a.db(0x89, 0x46, 0xF2)              # mov [bp-14], ax  (jamo_idx 0..50)

    # 이전 글자가 없으면(SI < 2) 그냥 추가
    a.db(0x83, 0xFE, 0x02)              # cmp si, 2
    a.jcc16(0x72, "append_plain")       # jb append_plain

    # 모음(19..39) vs 자음/겹받침(0..18, 40..50) 분기
    a.db(0x3D, 0x13, 0x00)              # cmp ax, 19
    a.jcc16(0x72, "input_consonant")    # jb input_consonant
    a.db(0x3D, 0x28, 0x00)              # cmp ax, 40
    a.jcc16(0x73, "input_consonant")    # jae input_consonant

    # ===== (A) 모음 입력: v = jamo_idx - 19 (0..20) =====
    a.db(0x2D, 0x13, 0x00)              # sub ax, 19
    a.db(0x89, 0x46, 0xF2)              # mov [bp-14], ax  (v = 0..20)

    # 이전 글자 로드: ax = ES:[buf_off + SI - 2]
    a.db(0x8B, 0x7E, 0xFE)              # mov di, [bp-2]
    a.db(0x01, 0xF7)                    # add di, si
    a.db(0x83, 0xEF, 0x02)              # sub di, 2
    a.db(0x26, 0x8B, 0x05)              # mov ax, es:[di]

    # Case A1: 이전 글자가 단독 초성 자모(al==0x84, 0x9F<=ah<=0xB1)
    a.db(0x3C, 0x84)                    # cmp al, 0x84
    a.jcc16(0x75, "vowel_check_syl")
    a.db(0x80, 0xFC, 0x9F)              # cmp ah, 0x9F
    a.jcc16(0x72, "vowel_check_syl")
    a.db(0x80, 0xFC, 0xB1)              # cmp ah, 0xB1
    a.jcc16(0x77, "vowel_check_syl")
    # cho = ah - 0x9F, jung = [bp-14], jong = 0 -> lookup(cho, v, 0)
    a.db(0x88, 0xE0)                    # mov al, ah
    a.db(0x2C, 0x9F)                    # sub al, 0x9F
    a.db(0x30, 0xE4)                    # xor ah, ah
    a.db(0x8B, 0x56, 0xF2)              # mov dx, [bp-14] (jung)
    a.db(0x31, 0xC9)                    # xor cx, cx      (jong=0)
    a.call("lookup_ks")                 # AX = sjis_le or 0
    a.db(0x09, 0xC0)                    # or ax, ax
    a.jcc16(0x74, "append_plain")
    # 성공: ES:[di] = ax (길이 유지!)
    a.db(0x26, 0x89, 0x05)              # mov es:[di], ax
    a.jmp("done")

    # Case A2/A3: 이전 글자가 완성형 한글 음절인지 분해
    a.label("vowel_check_syl")
    a.call("decode_ks_rev")             # input AX=sjis_le -> CF=0 성공: [bp-8]=cho, [bp-10]=jung, [bp-12]=jong
    a.jcc16(0x72, "append_plain")       # jc append_plain (한글 음절 아님)

    # jong == 0 이면 복합 모음 체크 (Case A2)
    a.db(0x83, 0x7E, 0xF4, 0x00)        # cmp word ptr [bp-12], 0
    a.jcc16(0x75, "vowel_dokkaebi")     # jne vowel_dokkaebi

    # 복합 모음 조합 테이블 검색: (prev_jung, v) -> new_jung
    a.mov_r16_lbl(0xBB, "tbl_jung_comb") # mov bx, tbl_jung_comb
    a.db(0x8A, 0x46, 0xF6)              # mov al, [bp-10] (prev_jung)
    a.db(0x8A, 0x66, 0xF2)              # mov ah, [bp-14] (v)
    a.db(0xB9, len(JUNG_COMB_LIST), 0x00)  # mov cx, 7
    a.label("jcomb_loop")
    a.db(0x39, 0x07)                    # cmp [bx], ax (al==j1 && ah==j2)
    a.rel8(0x74, "jcomb_hit")
    a.db(0x83, 0xC3, 0x03)              # add bx, 3
    a.rel8(0xE2, "jcomb_loop")          # loop jcomb_loop
    a.jmp("append_plain")

    a.label("jcomb_hit")
    a.db(0x8A, 0x57, 0x02)              # mov dl, [bx+2]
    a.db(0x30, 0xF6)                    # xor dh, dh
    a.db(0x8B, 0x46, 0xF8)              # mov ax, [bp-8]  (cho)
    a.db(0x31, 0xC9)                    # xor cx, cx      (jong=0)
    a.call("lookup_ks")
    a.db(0x09, 0xC0)                    # or ax, ax
    a.jcc16(0x74, "append_plain")
    a.db(0x26, 0x89, 0x05)              # mov es:[di], ax
    a.jmp("done")

    # Case A3: 도깨비불 (받침이 있는 음절 + 모음 -> 앞 음절 받침 분리 + 새 음절 생성)
    a.label("vowel_dokkaebi")
    # 버퍼 여유 공간 확인 (si < max_len)
    a.db(0x3B, 0x76, 0xFC)              # cmp si, [bp-4]
    a.jcc16(0x73, "done")               # jae done (최대 길이 도달 시 무시)

    # rem_jong = tbl_jong_split_rem[prev_jong], next_cho = tbl_jong_split_cho[prev_jong]
    a.db(0x8B, 0x5E, 0xF4)              # mov bx, [bp-12] (prev_jong)
    a.mov_r16_lbl(0xBA, "tbl_jong_split_cho")
    a.db(0x01, 0xD3)                    # add bx, dx
    a.db(0x8A, 0x07)                    # mov al, [bx]    (next_cho)
    a.db(0x30, 0xE4)                    # xor ah, ah
    a.db(0x8B, 0x56, 0xF2)              # mov dx, [bp-14] (v)
    a.db(0x31, 0xC9)                    # xor cx, cx      (jong=0)
    a.call("lookup_ks")                 # AX = 새 음절 sjis_le
    a.db(0x09, 0xC0)                    # or ax, ax
    a.jcc16(0x74, "append_plain")
    a.db(0x50)                          # push ax (새 음절 보관)

    # 앞 음절 = lookup(prev_cho, prev_jung, rem_jong)
    a.db(0x8B, 0x5E, 0xF4)              # mov bx, [bp-12]
    a.mov_r16_lbl(0xBA, "tbl_jong_split_rem")
    a.db(0x01, 0xD3)                    # add bx, dx
    a.db(0x8A, 0x0F)                    # mov cl, [bx]    (rem_jong)
    a.db(0x30, 0xED)                    # xor ch, ch
    a.db(0x8B, 0x46, 0xF8)              # mov ax, [bp-8]  (prev_cho)
    a.db(0x8B, 0x56, 0xF6)              # mov dx, [bp-10] (prev_jung)
    a.call("lookup_ks")                 # AX = 앞 음절 sjis_le
    a.db(0x5A)                          # pop dx (새 음절 복원)
    a.db(0x09, 0xC0)                    # or ax, ax
    a.jcc16(0x74, "append_plain")
    # 앞 음절 덮어쓰기 + 새 음절 추가 + SI += 2
    a.db(0x26, 0x89, 0x05)              # mov es:[di], ax
    a.db(0x26, 0x89, 0x55, 0x02)        # mov es:[di+2], dx
    a.db(0x83, 0xC6, 0x02)              # add si, 2
    a.jmp("done")

    # ===== (B) 자음 / 겹받침 입력 =====
    a.label("input_consonant")
    # jamo_idx -> jong_idx = tbl_jamo_to_jong[jamo_idx]
    a.db(0x8B, 0x5E, 0xF2)              # mov bx, [bp-14]
    a.mov_r16_lbl(0xBA, "tbl_jamo_to_jong")
    a.db(0x01, 0xD3)                    # add bx, dx
    a.db(0x8A, 0x07)                    # mov al, [bx]
    a.db(0x30, 0xE4)                    # xor ah, ah
    a.db(0x09, 0xC0)                    # or ax, ax (0이면 받침 불가: ㄸ/ㅃ/ㅉ)
    a.jcc16(0x74, "append_plain")
    a.db(0x89, 0x46, 0xF2)              # mov [bp-14], ax (in_jong 1..27)

    # 이전 글자 로드 및 역분해
    a.db(0x8B, 0x7E, 0xFE)              # mov di, [bp-2]
    a.db(0x01, 0xF7)                    # add di, si
    a.db(0x83, 0xEF, 0x02)              # sub di, 2
    a.db(0x26, 0x8B, 0x05)              # mov ax, es:[di]
    a.call("decode_ks_rev")
    a.jcc16(0x72, "append_plain")

    # prev_jong == 0 이면 바로 받침 결합 (Case B1)
    a.db(0x83, 0x7E, 0xF4, 0x00)        # cmp word ptr [bp-12], 0
    a.jcc16(0x75, "cons_check_double")
    a.db(0x8B, 0x46, 0xF8)              # mov ax, [bp-8]
    a.db(0x8B, 0x56, 0xF6)              # mov dx, [bp-10]
    a.db(0x8B, 0x4E, 0xF2)              # mov cx, [bp-14]
    a.call("lookup_ks")
    a.db(0x09, 0xC0)
    a.jcc16(0x74, "append_plain")
    a.db(0x26, 0x89, 0x05)              # mov es:[di], ax
    a.jmp("done")

    # Case B2: 이미 받침이 있으면 겹받침 조합 테이블 체크
    a.label("cons_check_double")
    a.mov_r16_lbl(0xBB, "tbl_jong_comb")
    a.db(0x8A, 0x46, 0xF4)              # mov al, [bp-12] (prev_jong)
    a.db(0x8A, 0x66, 0xF2)              # mov ah, [bp-14] (in_jong)
    a.db(0xB9, len(JONG_COMB_LIST), 0x00)  # mov cx, 11
    a.label("ccomb_loop")
    a.db(0x39, 0x07)                    # cmp [bx], ax
    a.rel8(0x74, "ccomb_hit")
    a.db(0x83, 0xC3, 0x03)              # add bx, 3
    a.rel8(0xE2, "ccomb_loop")          # loop ccomb_loop
    a.jmp("append_plain")

    a.label("ccomb_hit")
    a.db(0x8A, 0x4F, 0x02)              # mov cl, [bx+2]
    a.db(0x30, 0xED)                    # xor ch, ch
    a.db(0x8B, 0x46, 0xF8)              # mov ax, [bp-8]
    a.db(0x8B, 0x56, 0xF6)              # mov dx, [bp-10]
    a.call("lookup_ks")
    a.db(0x09, 0xC0)
    a.jcc16(0x74, "append_plain")
    a.db(0x26, 0x89, 0x05)              # mov es:[di], ax
    a.jmp("done")

    # ===== 일반 추가 (조합 불가 또는 비-자모 문자) =====
    a.label("append_plain")
    a.db(0x3B, 0x76, 0xFC)              # cmp si, [bp-4] (max_len)
    a.jcc16(0x73, "done")               # jae done
    # 혹시 [bp-6] 값을 ES:[buf_off + SI]에 확실히 기록
    a.db(0x8B, 0x7E, 0xFE)              # mov di, [bp-2]
    a.db(0x01, 0xF7)                    # add di, si
    a.db(0x8B, 0x46, 0xFA)              # mov ax, [bp-6]
    a.db(0x26, 0x89, 0x05)              # mov es:[di], ax
    a.db(0x83, 0xC6, 0x02)              # add si, 2
    a.jmp("done")

    # ===== (C) 백스페이스(←): 단계별 한글 분해 =====
    a.label("do_backspace")
    a.db(0x83, 0xFE, 0x02)              # cmp si, 2
    a.jcc16(0x72, "done")               # jb done

    a.db(0x8B, 0x7E, 0xFE)              # mov di, [bp-2]
    a.db(0x01, 0xF7)                    # add di, si
    a.db(0x83, 0xEF, 0x02)              # sub di, 2
    a.db(0x26, 0x8B, 0x05)              # mov ax, es:[di]
    a.call("decode_ks_rev")
    a.jcc16(0x72, "bs_delete_char")     # 한글 음절이 아니면 글자 통째로 삭제

    # 1) 받침이 있으면 받침 1단계 제거 (겹받침 -> 앞 받침, 홑받침 -> 0)
    a.db(0x83, 0x7E, 0xF4, 0x00)        # cmp word ptr [bp-12], 0
    a.jcc16(0x74, "bs_no_jong")
    a.db(0x8B, 0x5E, 0xF4)              # mov bx, [bp-12]
    a.mov_r16_lbl(0xBA, "tbl_jong_split_rem")
    a.db(0x01, 0xD3)                    # add bx, dx
    a.db(0x8A, 0x0F)                    # mov cl, [bx]
    a.db(0x30, 0xED)                    # xor ch, ch
    a.db(0x8B, 0x46, 0xF8)              # mov ax, [bp-8]
    a.db(0x8B, 0x56, 0xF6)              # mov dx, [bp-10]
    a.call("lookup_ks")
    a.db(0x09, 0xC0)
    a.jcc16(0x74, "bs_delete_char")
    a.db(0x26, 0x89, 0x05)              # mov es:[di], ax
    a.jmp("done")

    # 2) 받침이 없으면: 복합 모음이면 기본 모음으로, 단모음이면 초성 자모로 분해
    a.label("bs_no_jong")
    a.db(0x8B, 0x5E, 0xF6)              # mov bx, [bp-10] (prev_jung)
    a.mov_r16_lbl(0xBA, "tbl_jung_split")
    a.db(0x01, 0xD3)                    # add bx, dx
    a.db(0x8A, 0x17)                    # mov dl, [bx]
    a.db(0x80, 0xFA, 0xFF)              # cmp dl, 0xFF
    a.jcc16(0x74, "bs_to_cho")
    a.db(0x30, 0xF6)                    # xor dh, dh
    a.db(0x8B, 0x46, 0xF8)              # mov ax, [bp-8]
    a.db(0x31, 0xC9)                    # xor cx, cx
    a.call("lookup_ks")
    a.db(0x09, 0xC0)
    a.jcc16(0x74, "bs_to_cho")
    a.db(0x26, 0x89, 0x05)
    a.jmp("done")

    a.label("bs_to_cho")
    # 초성 자모(0x84, 0x9F + cho) 기록
    a.db(0x8A, 0x66, 0xF8)              # mov ah, [bp-8] (cho)
    a.db(0x80, 0xC4, 0x9F)              # add ah, 0x9F
    a.db(0xB0, 0x84)                    # mov al, 0x84
    a.db(0x26, 0x89, 0x05)              # mov es:[di], ax
    a.jmp("done")

    a.label("bs_delete_char")
    a.db(0x83, 0xEE, 0x02)              # sub si, 2

    # ----- 에필로그 -----
    a.label("done")
    a.db(0x07, 0x1F, 0x5F, 0x5A, 0x59, 0x5B, 0x58)  # pop es, ds, di, dx, cx, bx, ax
    a.db(0x89, 0xEC, 0x5D)              # mov sp, bp; pop bp
    a.db(0xCA, 0x02, 0x00)              # retf 2

    # =========================================================================
    # 서브루틴 1: lookup_ks(AX=cho, DX=jung, CX=jong) -> AX=sjis_le (실패시 0)
    #   KS_FWD (2350 * 4B, key 오름차순) 이진 탐색 (BX, CX, DX 수정, SI/DI 보존)
    # =========================================================================
    a.label("lookup_ks")
    a.db(0x56, 0x57)                    # push si; push di
    # key = (cho << 10) | (jung << 5) | jong -> 저장: DI
    a.db(0x51)                          # push cx (jong)
    a.db(0xB1, 0x0A, 0xD3, 0xE0)        # mov cl, 10; shl ax, cl
    a.db(0xB1, 0x05, 0xD3, 0xE2)        # mov cl, 5;  shl dx, cl
    a.db(0x09, 0xD0)                    # or ax, dx
    a.db(0x59)                          # pop cx
    a.db(0x09, 0xC8)                    # or ax, cx
    a.db(0x89, 0xC7)                    # mov di, ax  (target key)

    # lo = SI = 0, hi = CX = 2349 (0x092D)
    a.db(0x31, 0xF6)                    # xor si, si
    a.db(0xB9, 0x2D, 0x09)              # mov cx, 2349
    a.label("bsearch_loop")
    a.db(0x39, 0xCE)                    # cmp si, cx
    a.jcc16(0x7F, "bsearch_miss")       # jg bsearch_miss
    a.db(0x89, 0xF0)                    # mov ax, si
    a.db(0x01, 0xC8)                    # add ax, cx
    a.db(0xD1, 0xE8)                    # shr ax, 1   (mid)
    a.db(0x89, 0xC2)                    # mov dx, ax  (save mid)
    a.db(0xD1, 0xE0, 0xD1, 0xE0)        # shl ax, 1; shl ax, 1 (mid * 4)
    a.mov_r16_lbl(0xBB, "tbl_ks_fwd")
    a.db(0x01, 0xC3)                    # add bx, ax
    a.db(0x3B, 0x3F)                    # cmp di, [bx]
    a.rel8(0x74, "bsearch_hit")
    a.rel8(0x72, "bsearch_lo")
    # target > mid -> lo = mid + 1
    a.db(0x89, 0xD6, 0x46)              # mov si, dx; inc si
    a.jmp("bsearch_loop")
    a.label("bsearch_lo")
    # target < mid -> hi = mid - 1
    a.db(0x89, 0xD1, 0x49)              # mov cx, dx; dec cx
    a.jmp("bsearch_loop")
    a.label("bsearch_hit")
    a.db(0x8B, 0x47, 0x02)              # mov ax, [bx+2] (sjis_le)
    a.db(0x5F, 0x5E, 0xC3)              # pop di; pop si; ret
    a.label("bsearch_miss")
    a.db(0x31, 0xC0)                    # xor ax, ax
    a.db(0x5F, 0x5E, 0xC3)              # pop di; pop si; ret

    # =========================================================================
    # 서브루틴 2: decode_ks_rev(AX=sjis_le, al=s1, ah=s2)
    #   성공 시 CF=0, [bp-8]=cho, [bp-10]=jung, [bp-12]=jong
    #   실패 시 CF=1 (한글 음절 아님)
    # =========================================================================
    a.label("decode_ks_rev")
    a.db(0x53, 0x51, 0x52)              # push bx, cx, dx
    # 한글 범위는 s1 in 0x88..0x94
    a.db(0x3C, 0x88)                    # cmp al, 0x88
    a.jcc16(0x72, "rev_fail")
    a.db(0x3C, 0x94)                    # cmp al, 0x94
    a.jcc16(0x77, "rev_fail")
    # j1 = (s1 - 0x81) * 2 + 0x21
    a.db(0x2C, 0x81)                    # sub al, 0x81
    a.db(0xD0, 0xE0)                    # shl al, 1
    a.db(0x04, 0x21)                    # add al, 0x21 (j1 in AL)
    # s2 -> j2 (AH)
    a.db(0x80, 0xFC, 0x40)              # cmp ah, 0x40
    a.jcc16(0x72, "rev_fail")
    a.db(0x80, 0xFC, 0x7F)              # cmp ah, 0x7F
    a.jcc16(0x74, "rev_fail")
    a.db(0x80, 0xFC, 0xFC)              # cmp ah, 0xFC
    a.jcc16(0x77, "rev_fail")
    a.db(0x80, 0xFC, 0x9F)              # cmp ah, 0x9F
    a.rel8(0x73, "rev_high")
    # s2 < 0x9F: if s2 >= 0x80 -> s2 -= 1; j2 = s2 - 0x1F
    a.db(0x80, 0xFC, 0x80)              # cmp ah, 0x80
    a.rel8(0x72, "rev_lo_sub")
    a.db(0xFE, 0xCC)                    # dec ah
    a.label("rev_lo_sub")
    a.db(0x80, 0xEC, 0x1F)              # sub ah, 0x1F
    a.rel8(0xEB, "rev_calc_idx")
    a.label("rev_high")
    # s2 >= 0x9F: j1 += 1; j2 = s2 - 0x7E
    a.db(0xFE, 0xC0)                    # inc al
    a.db(0x80, 0xEC, 0x7E)              # sub ah, 0x7E

    a.label("rev_calc_idx")
    # 범위 검사: 0x30 <= j1 <= 0x48, 0x21 <= j2 <= 0x7E
    a.db(0x3C, 0x30)
    a.jcc16(0x72, "rev_fail")
    a.db(0x3C, 0x48)
    a.jcc16(0x77, "rev_fail")
    a.db(0x80, 0xFC, 0x21)
    a.jcc16(0x72, "rev_fail")
    a.db(0x80, 0xFC, 0x7E)
    a.jcc16(0x77, "rev_fail")

    # idx = (j1 - 0x30) * 94 + (j2 - 0x21)
    a.db(0x2C, 0x30)                    # sub al, 0x30
    a.db(0x80, 0xEC, 0x21)              # sub ah, 0x21
    a.db(0x88, 0xE2)                    # mov dl, ah
    a.db(0x30, 0xF6)                    # xor dh, dh  (dx = j2 - 0x21)
    a.db(0xB4, 0x5E)                    # mov ah, 94 (0x5E)
    a.db(0xF6, 0xE4)                    # mul ah      (ax = al * 94)
    a.db(0x01, 0xD0)                    # add ax, dx
    a.db(0xD1, 0xE0)                    # shl ax, 1   (*2 bytes)
    a.mov_r16_lbl(0xBB, "tbl_ks_rev")
    a.db(0x01, 0xC3)                    # add bx, ax
    a.db(0x8B, 0x07)                    # mov ax, [bx] (key)
    a.db(0x3D, 0xFF, 0xFF)              # cmp ax, 0xFFFF
    a.jcc16(0x74, "rev_fail")

    # key 언팩: jong = ax & 0x1F, jung = (ax >> 5) & 0x1F, cho = ax >> 10
    a.db(0x89, 0xC2)                    # mov dx, ax
    a.db(0x83, 0xE2, 0x1F)              # and dx, 0x1F
    a.db(0x89, 0x56, 0xF4)              # mov [bp-12], dx (jong)
    a.db(0xB1, 0x05, 0xD3, 0xE8)        # mov cl, 5; shr ax, cl
    a.db(0x89, 0xC2)                    # mov dx, ax
    a.db(0x83, 0xE2, 0x1F)              # and dx, 0x1F
    a.db(0x89, 0x56, 0xF6)              # mov [bp-10], dx (jung)
    a.db(0xB1, 0x05, 0xD3, 0xE8)        # mov cl, 5; shr ax, cl
    a.db(0x89, 0x46, 0xF8)              # mov [bp-8], ax  (cho)

    a.db(0xF8)                          # clc (CF=0: 성공)
    a.db(0x5A, 0x59, 0x5B, 0xC3)        # pop dx, cx, bx; ret

    a.label("rev_fail")
    a.db(0xF9)                          # stc (CF=1: 실패)
    a.db(0x5A, 0x59, 0x5B, 0xC3)        # pop dx, cx, bx; ret

    # =========================================================================
    # 데이터 테이블 섹션 (CS 세그먼트 내부)
    # =========================================================================
    a.align16()
    a.label("tbl_jamo_to_jong")
    a.raw(JAMO_TO_JONG)

    a.label("tbl_jung_split")
    a.raw(bytes(JUNG_SPLIT))

    a.label("tbl_jong_split_rem")
    a.raw(bytes(JONG_SPLIT_REM))

    a.label("tbl_jong_split_cho")
    a.raw(bytes(JONG_SPLIT_CHO))

    a.label("tbl_jung_comb")
    for j1, j2, jc in JUNG_COMB_LIST:
        a.db(j1, j2, jc)

    a.label("tbl_jong_comb")
    for c1, c2, cc in JONG_COMB_LIST:
        a.db(c1, c2, cc)

    a.align16()
    a.label("tbl_ks_fwd")
    for key, sjis_le in fwd:
        a.dw(key, sjis_le)

    a.label("tbl_ks_rev")
    for key in rev:
        a.dw(key)

    a.align16()
    return a.finalize()


# ---------------------------------------------------------------------------
# 5. 내장 16-bit x86 실행기 (실제 생성된 머신코드 자가검증용!)
# ---------------------------------------------------------------------------
def run_x86_automaton_self_test(seg_bytes: bytes) -> None:
    """build_hangul_segment()가 출력한 실제 16-bit x86 바이트를 에뮬레이션 실행해 100% 검증!"""
    # 간단한 2-세그먼트(CS=DS=seg_bytes, SS=ES=64KB RAM) 8086 실행기
    code = seg_bytes

    def exec_step(buf_bytes: bytearray, cur_len: int, max_len: int, clicked_2b: bytes | None) -> tuple[bytes, int]:
        mem = bytearray(65536)
        buf_off = 0x1000
        mem[buf_off : buf_off + len(buf_bytes)] = buf_bytes
        is_bs = clicked_2b is None
        if not is_bs:
            mem[buf_off + cur_len : buf_off + cur_len + 2] = clicked_2b

        regs = {"ax": 0 if is_bs else 1, "bx": buf_off, "cx": max_len, "dx": 0, "si": cur_len, "di": 0, "bp": 0x8000, "sp": 0x7FF0}
        sregs = {"cs": 0x2000, "ds": 0x1000, "es": 0x1000, "ss": 0x3000}
        flags = {"zf": 0, "cf": 0, "sf": 0, "of": 0}

        def r_seg(seg):
            return code if seg == 0x2000 else mem

        def rd8(seg, off):
            return r_seg(seg)[off & 0xFFFF]

        def rd16(seg, off):
            b = r_seg(seg)
            return b[off & 0xFFFF] | (b[(off + 1) & 0xFFFF] << 8)

        def wr16(seg, off, val):
            assert seg != 0x2000, "write to CS!"
            mem[off & 0xFFFF] = val & 0xFF
            mem[(off + 1) & 0xFFFF] = (val >> 8) & 0xFF

        def push16(val):
            regs["sp"] = (regs["sp"] - 2) & 0xFFFF
            wr16(sregs["ss"], regs["sp"], val)

        def pop16():
            v = rd16(sregs["ss"], regs["sp"])
            regs["sp"] = (regs["sp"] + 2) & 0xFFFF
            return v

        def set_cmp8(a, b):
            a &= 0xFF; b &= 0xFF
            res = (a - b) & 0xFF
            flags["zf"] = int(res == 0)
            flags["cf"] = int(a < b)
            flags["sf"] = int((res & 0x80) != 0)
            flags["of"] = int(((a ^ b) & (a ^ res) & 0x80) != 0)

        def set_cmp16(a, b):
            a &= 0xFFFF; b &= 0xFFFF
            res = (a - b) & 0xFFFF
            flags["zf"] = int(res == 0)
            flags["cf"] = int(a < b)
            flags["sf"] = int((res & 0x8000) != 0)
            flags["of"] = int(((a ^ b) & (a ^ res) & 0x8000) != 0)

        def set_zsf16(v):
            v &= 0xFFFF
            flags["zf"] = int(v == 0)
            flags["sf"] = int((v & 0x8000) != 0)
            flags["cf"] = 0
            flags["of"] = 0

        # 호출 시뮬레이션: push buf_seg(0x3000), lcall 0x2000:0x0000
        push16(0x3000)
        push16(0x9999)  # dummy ret CS
        push16(0xEEEE)  # dummy ret IP
        ip = 0

        r16_names = ["ax", "cx", "dx", "bx", "sp", "bp", "si", "di"]
        r8_map = [("ax", 0), ("cx", 0), ("dx", 0), ("bx", 0), ("ax", 8), ("cx", 8), ("dx", 8), ("bx", 8)]

        def get_r8(idx):
            rn, sh = r8_map[idx]
            return (regs[rn] >> sh) & 0xFF

        def set_r8(idx, val):
            rn, sh = r8_map[idx]
            val &= 0xFF
            if sh == 0:
                regs[rn] = (regs[rn] & 0xFF00) | val
            else:
                regs[rn] = (regs[rn] & 0x00FF) | (val << 8)

        def s8(v):
            return v - 256 if v >= 128 else v

        def s16(v):
            return v - 65536 if v >= 32768 else v

        def decode_ea(modrm, seg_ov):
            nonlocal ip
            mod = (modrm >> 6) & 3
            rm = modrm & 7
            assert mod != 3
            seg = seg_ov
            if mod == 0 and rm == 6:
                off = rd16(sregs["cs"], ip); ip += 2
                return (seg or sregs["ds"]), off
            if rm == 5:
                base = regs["di"]; def_seg = sregs["ds"]
            elif rm == 6:
                base = regs["bp"]; def_seg = sregs["ss"]
            elif rm == 7:
                base = regs["bx"]; def_seg = sregs["ds"]
            else:
                raise NotImplementedError(f"rm={rm}")
            disp = 0
            if mod == 1:
                disp = s8(code[ip]); ip += 1
            elif mod == 2:
                disp = s16(rd16(sregs["cs"], ip)); ip += 2
            return (seg or def_seg), (base + disp) & 0xFFFF

        steps = 0
        while steps < 50000:
            steps += 1
            seg_ov = None
            op = code[ip]; ip += 1
            if op == 0x26:
                seg_ov = sregs["es"]; op = code[ip]; ip += 1

            if 0x50 <= op <= 0x57:
                push16(regs[r16_names[op - 0x50]])
            elif 0x58 <= op <= 0x5F:
                regs[r16_names[op - 0x58]] = pop16()
            elif op == 0x0E: push16(sregs["cs"])
            elif op == 0x1E: push16(sregs["ds"])
            elif op == 0x06: push16(sregs["es"])
            elif op == 0x1F: sregs["ds"] = pop16()
            elif op == 0x07: sregs["es"] = pop16()
            elif op == 0x46: regs["si"] = (regs["si"] + 1) & 0xFFFF
            elif op == 0x49: regs["cx"] = (regs["cx"] - 1) & 0xFFFF
            elif op == 0xF8: flags["cf"] = 0
            elif op == 0xF9: flags["cf"] = 1
            elif op == 0xC3: ip = pop16()
            elif op == 0xCA:
                imm = rd16(sregs["cs"], ip); ip += 2
                rip = pop16(); rcs = pop16()
                regs["sp"] = (regs["sp"] + imm) & 0xFFFF
                assert rip == 0xEEEE and rcs == 0x9999
                break
            elif op == 0xE8:
                rel = s16(rd16(sregs["cs"], ip)); ip += 2
                push16(ip); ip = (ip + rel) & 0xFFFF
            elif op == 0xE9:
                rel = s16(rd16(sregs["cs"], ip)); ip += 2
                ip = (ip + rel) & 0xFFFF
            elif op == 0xEB:
                rel = s8(code[ip]); ip += 1
                ip = (ip + rel) & 0xFFFF
            elif op == 0xE2:
                rel = s8(code[ip]); ip += 1
                regs["cx"] = (regs["cx"] - 1) & 0xFFFF
                if regs["cx"] != 0:
                    ip = (ip + rel) & 0xFFFF
            elif 0x70 <= op <= 0x7F:
                rel = s8(code[ip]); ip += 1
                cond = {
                    0x72: flags["cf"] == 1,
                    0x73: flags["cf"] == 0,
                    0x74: flags["zf"] == 1,
                    0x75: flags["zf"] == 0,
                    0x76: flags["cf"] == 1 or flags["zf"] == 1,
                    0x77: flags["cf"] == 0 and flags["zf"] == 0,
                    0x7E: flags["zf"] == 1 or (flags["sf"] != flags["of"]),
                    0x7F: flags["zf"] == 0 and (flags["sf"] == flags["of"]),
                }[op]
                if cond:
                    ip = (ip + rel) & 0xFFFF
            elif 0xB0 <= op <= 0xB7:
                set_r8(op - 0xB0, code[ip]); ip += 1
            elif 0xB8 <= op <= 0xBF:
                regs[r16_names[op - 0xB8]] = rd16(sregs["cs"], ip); ip += 2
            elif op == 0x04: set_r8(0, (get_r8(0) + code[ip]) & 0xFF); ip += 1
            elif op == 0x2C: set_r8(0, (get_r8(0) - code[ip]) & 0xFF); ip += 1
            elif op == 0x3C: set_cmp8(get_r8(0), code[ip]); ip += 1
            elif op == 0x2D:
                imm = rd16(sregs["cs"], ip); ip += 2
                regs["ax"] = (regs["ax"] - imm) & 0xFFFF
            elif op == 0x3D:
                imm = rd16(sregs["cs"], ip); ip += 2
                set_cmp16(regs["ax"], imm)
            elif op == 0x8E:
                m = code[ip]; ip += 1
                seg, off = decode_ea(m, seg_ov)
                sreg = ["es", "cs", "ss", "ds"][(m >> 3) & 3]
                sregs[sreg] = rd16(seg, off)
            elif op in (0x88, 0x89, 0x8A, 0x8B, 0x01, 0x09, 0x30, 0x31, 0x39, 0x3B):
                m = code[ip]; ip += 1
                mod, reg, rm = (m >> 6) & 3, (m >> 3) & 7, m & 7
                if mod == 3:
                    if op == 0x88: set_r8(rm, get_r8(reg))
                    elif op == 0x89: regs[r16_names[rm]] = regs[r16_names[reg]]
                    elif op == 0x01: regs[r16_names[rm]] = (regs[r16_names[rm]] + regs[r16_names[reg]]) & 0xFFFF
                    elif op == 0x09:
                        regs[r16_names[rm]] |= regs[r16_names[reg]]
                        set_zsf16(regs[r16_names[rm]])
                    elif op == 0x30: set_r8(rm, get_r8(rm) ^ get_r8(reg))
                    elif op == 0x31:
                        regs[r16_names[rm]] ^= regs[r16_names[reg]]
                        set_zsf16(regs[r16_names[rm]])
                    elif op == 0x39: set_cmp16(regs[r16_names[rm]], regs[r16_names[reg]])
                    elif op == 0x3B: set_cmp16(regs[r16_names[reg]], regs[r16_names[rm]])
                    else: raise NotImplementedError(hex(op))
                else:
                    seg, off = decode_ea(m, seg_ov)
                    if op == 0x89: wr16(seg, off, regs[r16_names[reg]])
                    elif op == 0x8A: set_r8(reg, rd8(seg, off))
                    elif op == 0x8B: regs[r16_names[reg]] = rd16(seg, off)
                    elif op == 0x39: set_cmp16(rd16(seg, off), regs[r16_names[reg]])
                    elif op == 0x3B: set_cmp16(regs[r16_names[reg]], rd16(seg, off))
                    else: raise NotImplementedError(hex(op))
            elif op == 0x80:
                m = code[ip]; ip += 1
                subop, rm = (m >> 3) & 7, m & 7
                assert (m >> 6) == 3
                imm = code[ip]; ip += 1
                v = get_r8(rm)
                if subop == 0: set_r8(rm, (v + imm) & 0xFF)
                elif subop == 5: set_r8(rm, (v - imm) & 0xFF)
                elif subop == 7: set_cmp8(v, imm)
                else: raise NotImplementedError(f"0x80/{subop}")
            elif op == 0x83:
                m = code[ip]; ip += 1
                mod, subop, rm = (m >> 6) & 3, (m >> 3) & 7, m & 7
                if mod == 3:
                    imm = s8(code[ip]) & 0xFFFF; ip += 1
                    rn = r16_names[rm]
                    if subop == 0: regs[rn] = (regs[rn] + imm) & 0xFFFF
                    elif subop == 4: regs[rn] &= imm; set_zsf16(regs[rn])
                    elif subop == 5: regs[rn] = (regs[rn] - imm) & 0xFFFF
                    elif subop == 7: set_cmp16(regs[rn], imm)
                    else: raise NotImplementedError(f"0x83/{subop}")
                else:
                    seg, off = decode_ea(m, seg_ov)
                    imm = s8(code[ip]) & 0xFFFF; ip += 1
                    assert subop == 7
                    set_cmp16(rd16(seg, off), imm)
            elif op in (0xD0, 0xD1, 0xD3):
                m = code[ip]; ip += 1
                subop, rm = (m >> 3) & 7, m & 7
                cnt = 1 if op in (0xD0, 0xD1) else (regs["cx"] & 0xFF)
                if op == 0xD0:
                    assert subop == 4
                    set_r8(rm, (get_r8(rm) << 1) & 0xFF)
                else:
                    rn = r16_names[rm]
                    if subop == 4: regs[rn] = (regs[rn] << cnt) & 0xFFFF
                    elif subop == 5: regs[rn] = (regs[rn] >> cnt) & 0xFFFF
                    else: raise NotImplementedError(f"shift/{subop}")
            elif op == 0xFE:
                m = code[ip]; ip += 1
                subop, rm = (m >> 3) & 7, m & 7
                if subop == 0: set_r8(rm, (get_r8(rm) + 1) & 0xFF)
                elif subop == 1: set_r8(rm, (get_r8(rm) - 1) & 0xFF)
                else: raise NotImplementedError(f"0xFE/{subop}")
            elif op == 0xF6:
                m = code[ip]; ip += 1
                assert ((m >> 3) & 7) == 4
                regs["ax"] = (get_r8(0) * get_r8(m & 7)) & 0xFFFF
            else:
                raise NotImplementedError(f"Unsupported opcode 0x{op:02X} at IP={hex(ip-1)}")

        new_len = regs["si"]
        return bytes(mem[buf_off : buf_off + new_len]), new_len

    def decode_out(b: bytes) -> str:
        rev_jamo = {v: k for k, v in JAMO_SJIS_MAP.items()}
        out = []
        for i in range(0, len(b), 2):
            pair = b[i : i + 2]
            if pair in rev_jamo:
                out.append(rev_jamo[pair])
            else:
                out.append(pc98_korean.decode_pc98_korean(pair))
        return "".join(out)

    def type_seq(seq: list[str], max_len: int = 16) -> str:
        buf = bytearray()
        cur = 0
        for token in seq:
            if token == "←":
                res, cur = exec_step(buf, cur, max_len, None)
            else:
                res, cur = exec_step(buf, cur, max_len, encode_grid_cell(token))
            buf = bytearray(res)
        return decode_out(bytes(buf))

    cases = [
        (list("ㄱㅣㅁㅊㅓㄹㅅㅜ"), "김철수"),
        (list("ㅎㅗㅏㅇㄱㅣㄹㄷㅗㅇ"), "황길동"),
        (list("ㄱㅏㄴㅏㄷㅏ"), "가나다"),
        (list("ㄷㅏㄹㄱㅣ"), "달기"),
        (list("ㄷㅏㄹㄱ"), "닭"),
        (list("ㄷㅏㄹㄱ←"), "달"),
        (list("ㄷㅏㄹㄱ←←"), "다"),
        (list("ㄷㅏㄹㄱ←←←"), "ㄷ"),
        (list("ㄷㅏㄹㄱ←←←←"), ""),
        (list("ㅎㅗㅏ←"), "호"),
        (list("ㅇㅡㅣㅅㅏ"), "의사"),
        (list("피ㄹㅣㄹ"), "피릴"),
        (list("Ａㄱㅏㄴ"), "Ａ간"),
        (list("ㅅㅏㄹㅏㅇㅎㅐ"), "사랑해"),
        (list("ㄲㅜㅁㅇㅣㅇㅑ"), "꿈이야"),
        (list("ㄱㅏㅄ"), "값"),
        (list("ㄴㅓㄳ"), "넋"),
        (list("ㅇㅏㄴㅈ"), "앉"),
        (list("ㄱㅏㄳ"), "가ㄳ"),  # KS X 1001 미지원 음절은 안전하게 분리 유지
    ]
    for seq, expected in cases:
        got = type_seq(seq)
        assert got == expected, f"x86 오토마타 실패: {''.join(seq)} -> got {got!r}, expected {expected!r}"
    print(f"  [16-bit x86 머신코드 자가검증 통과] {len(cases)}/{len(cases)} 시나리오 100% 일치 (세그먼트 크기: {len(seg_bytes):,}B)")


# ---------------------------------------------------------------------------
# 6. DOS MZ EXE 패처 (Nooch 1 / Nooch 2 / Nooch 3 공용)
# ---------------------------------------------------------------------------
def _inject_mz_segment(exe_bytes: bytes, seg_bytes: bytes, hook_img_off: int, hook_call_stub: bytes, reloc_in_stub_off: int) -> bytes:
    """Borland/Turbo C Large-Model MZ EXE의 SS 위치에 새 세그먼트를 삽입하고 SS를 상향,
    hook_img_off에 패치 스텁 기록 + 재배치 테이블에 1개 엔트리 추가."""
    vals = list(struct.unpack_from("<14H", exe_bytes, 0))
    sig, cblp, cp, crlc, cparhdr, minalloc, maxalloc, orig_ss, sp, csum, ip, cs, lfarlc, ovno = vals
    assert sig == 0x5A4D, "Not MZ EXE"

    hdr_sz = cparhdr * 16
    reloc_end = lfarlc + crlc * 4
    assert reloc_end + 4 <= hdr_sz, "No free space in MZ header for 1 relocation!"

    orig_img = exe_bytes[hdr_sz:]
    new_seg = orig_ss  # BSS 끝(=원래 SS 시작)에 새 세그먼트 배치!
    assert len(orig_img) <= new_seg * 16

    # 패딩(BSS 0x00) + 새 세그먼트 추가
    padded = bytearray(orig_img)
    padded += b"\x00" * (new_seg * 16 - len(padded))
    assert len(padded) == new_seg * 16
    padded += seg_bytes
    while len(padded) & 15:
        padded.append(0)

    seg_paras = (len(padded) - new_seg * 16) // 16
    new_ss = orig_ss + seg_paras

    # hook_img_off 위치에 패치 스텁 쓰기 (호출 대상 세그먼트 = new_seg)
    padded[hook_img_off : hook_img_off + len(hook_call_stub)] = hook_call_stub
    # MZ 재배치 엔트리 계산 (reloc_seg : reloc_off 가 이미지 내 `hook_img_off + reloc_in_stub_off` 를 가리킴)
    reloc_linear = hook_img_off + reloc_in_stub_off
    reloc_seg = (reloc_linear >> 4) & 0xFFFF
    reloc_off = reloc_linear & 0x0F

    # 새 MZ 헤더 구성
    hdr = bytearray(exe_bytes[:hdr_sz])
    struct.pack_into("<HH", hdr, reloc_end, reloc_off, reloc_seg)
    total_size = hdr_sz + len(padded)
    new_cp = (total_size + 511) // 512
    new_cblp = total_size % 512
    # minalloc은 스택 확보 여유 유지 (최소 0x200 paras = 8KB)
    new_minalloc = max(0x200, minalloc - seg_paras) if minalloc > seg_paras else 0x200

    struct.pack_into("<H", hdr, 2, new_cblp)
    struct.pack_into("<H", hdr, 4, new_cp)
    struct.pack_into("<H", hdr, 6, crlc + 1)
    struct.pack_into("<H", hdr, 10, new_minalloc)
    struct.pack_into("<H", hdr, 14, new_ss)

    return bytes(hdr) + bytes(padded)


def _replace_grid_in_exe(buf: bytearray, start_file_off: int, with_crlf: bool) -> None:
    p = start_file_off
    for row_chars in KEYBOARD_ROWS_15:
        end = buf.find(b"\x00", p)
        row_bytes = build_grid_row_bytes(row_chars, with_crlf=with_crlf)
        assert end - p == len(row_bytes), f"Row len mismatch at {hex(p)}: {end-p} != {len(row_bytes)}"
        buf[p:end] = row_bytes
        p = end + 1


def patch_nooch1_hangul_name(exe_bytes: bytes) -> bytes:
    """NOOCH.EXE: 15x17 한글 조합 키보드 + '終'->'완' + 16-bit 한글 오토마타 주입"""
    seg = build_hangul_segment()
    buf = bytearray(exe_bytes)
    hdr_sz = struct.unpack_from("<H", buf, 8)[0] * 16
    orig_ss = struct.unpack_from("<H", buf, 14)[0]

    # 1) 15행 키보드 격자 교체 (0x1456A, CRLF 포함 52B/행)
    _replace_grid_in_exe(buf, 0x1456A, with_crlf=True)
    # 2) '終' 비교 상수 교체: DS=0x12320, DS:0x1383 -> file off = hdr_sz + 0x12320 + 0x1383
    end_btn_off = hdr_sz + 0x12320 + 0x1383
    assert buf[end_btn_off : end_btn_off + 2] == "終".encode("cp932"), buf[end_btn_off : end_btn_off + 2].hex()
    buf[end_btn_off : end_btn_off + 2] = pc98_korean.encode_char_pc98("완")

    # 3) 0xC75B..0xC770 (22바이트) 후킹: push ss; lea bx,[bp-0x24]; mov cx,0x10; lcall orig_ss:0; nop*10
    hook_off = 0xC75B
    stub = bytearray([
        0x16,                    # push ss
        0x8D, 0x5E, 0xDC,        # lea bx, [bp-0x24]
        0xB9, 0x10, 0x00,        # mov cx, 16 (8글자)
        0x9A, 0x00, 0x00,        # lcall orig_ss:0x0000
    ]) + struct.pack("<H", orig_ss)
    stub += b"\x90" * (22 - len(stub))
    assert len(stub) == 22

    return _inject_mz_segment(bytes(buf), seg, hook_off, bytes(stub), reloc_in_stub_off=10)


def patch_nooch2_hangul_name(exe_bytes: bytes) -> bytes:
    """NOOCH2.EXE: 15x17 한글 조합 키보드 + '終'->'완' + 16-bit 한글 오토마타 주입"""
    seg = build_hangul_segment()
    buf = bytearray(exe_bytes)
    hdr_sz = struct.unpack_from("<H", buf, 8)[0] * 16
    orig_ss = struct.unpack_from("<H", buf, 14)[0]

    # 1) 15행 키보드 격자 교체 (0x24CE3, CRLF 없이 50B/행)
    _replace_grid_in_exe(buf, 0x24CE3, with_crlf=False)
    # 2) '終' 비교 상수 교체: DS=0x20200, DS:0x2DDD (Row 14 끝과 공유되어 이미 '완'으로 교체되었을 수 있음)
    end_btn_off = hdr_sz + 0x20200 + 0x2DDD
    wan = pc98_korean.encode_char_pc98("완")
    assert buf[end_btn_off : end_btn_off + 2] in ("終".encode("cp932"), wan), buf[end_btn_off : end_btn_off + 2].hex()
    buf[end_btn_off : end_btn_off + 2] = wan

    # 3) 0x1875B..0x18770 (22바이트) 후킹: push ss; lea bx,[bp-0x28]; mov cx,0x14; lcall orig_ss:0; nop*10
    hook_off = 0x1875B
    stub = bytearray([
        0x16,                    # push ss
        0x8D, 0x5E, 0xD8,        # lea bx, [bp-0x28]
        0xB9, 0x14, 0x00,        # mov cx, 20 (10글자)
        0x9A, 0x00, 0x00,        # lcall orig_ss:0x0000
    ]) + struct.pack("<H", orig_ss)
    stub += b"\x90" * (22 - len(stub))
    assert len(stub) == 22

    return _inject_mz_segment(bytes(buf), seg, hook_off, bytes(stub), reloc_in_stub_off=10)


def build_nooch3_nsel_dat() -> bytes:
    """NOOCH3 B\\NSEL.DAT: 15행 한글 조합 키보드 파일 생성"""
    out = bytearray()
    for row_chars in KEYBOARD_ROWS_15:
        out += build_grid_row_bytes(row_chars, with_crlf=True)
    out.append(0x1A)  # DOS EOF
    return bytes(out)


def patch_nooch3_hangul_name(exe_bytes: bytes) -> bytes:
    """NK3.EXE: '終'->'완' + 16-bit 한글 오토마타 주입"""
    seg = build_hangul_segment()
    buf = bytearray(exe_bytes)
    hdr_sz = struct.unpack_from("<H", buf, 8)[0] * 16
    orig_ss = struct.unpack_from("<H", buf, 14)[0]

    # 1) '終' 비교 상수 교체: DS=0x15B60, DS:0x9CA
    end_btn_off = hdr_sz + 0x15B60 + 0x9CA
    assert buf[end_btn_off : end_btn_off + 2] == "終".encode("cp932"), buf[end_btn_off : end_btn_off + 2].hex()
    buf[end_btn_off : end_btn_off + 2] = pc98_korean.encode_char_pc98("완")

    # 2) 0xFED7..0xFEEC (22바이트) 후킹: push ds; mov bx,0x6040; mov cx,0x0C; xchg si,di; lcall orig_ss:0; xchg si,di
    hook_off = 0xFED7
    stub = bytearray([
        0x1E,                    # push ds
        0xBB, 0x40, 0x60,        # mov bx, 0x6040
        0xB9, 0x0C, 0x00,        # mov cx, 12 (6글자)
        0x87, 0xF7,              # xchg si, di
        0x9A, 0x00, 0x00,        # lcall orig_ss:0x0000
    ]) + struct.pack("<H", orig_ss) + bytearray([
        0x87, 0xF7,              # xchg si, di
    ])
    stub += b"\x90" * (22 - len(stub))
    assert len(stub) == 22

    return _inject_mz_segment(bytes(buf), seg, hook_off, bytes(stub), reloc_in_stub_off=12)


def main() -> int:
    parser = argparse.ArgumentParser(description="Nooch 1/2/3 조합식 한글 이름 입력기 패처 및 자가검증")
    parser.add_argument("--self-test", action="store_true", help="16-bit x86 오토마타 머신코드 실행 자가검증")
    parser.add_argument("--patch-fonts", default=None, help="지정 폴더 내 모든 anex86*.bmp 폰트에 51자 한글 자모 글리프 주입")
    args = parser.parse_args()

    seg = build_hangul_segment()
    if args.self_test:
        run_x86_automaton_self_test(seg)
    if args.patch_fonts:
        root = Path(args.patch_fonts)
        bmps = sorted(root.rglob("*.bmp"))
        for bp in bmps:
            patch_font_bmp_with_jamo(bp)
            print(f"  [폰트 자모 51자 주입 완료] {bp}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
