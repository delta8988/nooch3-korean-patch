#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gaiji_font_patch.py - PC-98 폰트리스(Fontless) GAIJI 한글 렌더링 엔진 & EXE 패처 (Nooch 1·2·3 공용)

원리:
  - 외부 에뮬레이터 폰트 파일(anex86.bmp)을 설치하지 않아도 모든 PC-98 에뮬레이터(Neko Project II,
    Anex86, T98-Next, MAME 등) 및 실기에서 한글이 선명하게 출력되도록 PC-98 하드웨어 외자(GAIJI)
    CG-RAM(INT 18h AH=1Ah, JIS 0x7631..0x777E, 172개 슬롯; 게임 자체 외자 0x7621..0x7630 16개 보존)을
    동적 캐시로 활용.
  - 게임 EXE의 모든 0xA000(Text VRAM) / 0xA200(Attr VRAM) 참조 및 Borland C conio 초기화를
    세그먼트 내 그림자 버퍼(shadow_tvram / shadow_avram, 정확히 +0x200 패러그래프 간격)로 리다이렉트.
  - INT 18h(키보드/커서/CRT) 및 INT 21h(키/타이머 폴링, 종료 시 벡터 복원) 훅에서
    shadow_tvram 변경 시에만 2-패스 스캔으로:
      1) ASCII, JIS 기호(【】「」！？… 등), 게임 자체 외자(0x56xx/0x57xx) -> 실제 0xA000으로 직통 (슬롯 0개 소모!)
      2) KS X 1001 한글 2,350자(JIS 0x3021..0x487E) + 조합용 자모 51자(JIS 0x2821..0x2853) ->
         172개 GAIJI 슬롯에 동적 할당, 캐시 미스 시에만 KRFONT16.DAT(76,832B)에서 32B 읽어
         INT 18h AH=1Ah로 업로드(홀수 컬럼 배치 시 좌/우 바이트 스왑 자동 처리).
  - 순수 80186/286 16-bit 기계어(FS/GS 미사용), 세그먼트 총 크기 32KB(코드+테이블 16KB + 그림자 VRAM 16KB).
"""

import argparse
import struct
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# ---------------------------------------------------------------------------
# 1. KRFONT16.DAT 생성기 (anex86.bmp -> 2,401글자 * 32바이트 = 76,832바이트)
# ---------------------------------------------------------------------------
NUM_SYLLABLES = 25 * 94  # 2,350 (JIS 0x3021..0x487E 완성형 한글)
NUM_JIS_SYMS  = 8 * 94   #   752 (JIS 0x2121..0x287E 기호·전각영숫자·괘선·자모 51자 포함)
TOTAL_GLYPHS  = NUM_SYLLABLES + NUM_JIS_SYMS  # 3,102 (99,264 bytes)
TOTAL_KEYS    = TOTAL_GLYPHS                  # 3,102 (짝/홀수 열 동일 — 스왑 미사용!)
GAIJI_BASE_SLOT = 16     # 0..15(0x7621..0x7630)는 게임 자체 GAIJI용 예약!
GAIJI_NUM_SLOTS = 188 - GAIJI_BASE_SLOT  # 172개 동적 한글/기호 슬롯 (0x7631..0x777E)


def _extract_glyph_from_anex86_bmp(bmp_bytes: bytes, jis1: int, jis2: int) -> bytes:
    """anex86.bmp(2048x2048 1bpp bottom-up, 0=검정 잉크)에서 16x16 글리프 32바이트 추출.
    반환 형식: PC-98 INT 18h AH=1Ah 표준 (16행 * 2바이트, MSB=좌측, 1=잉크)."""
    pixel_off = struct.unpack_from("<I", bmp_bytes, 10)[0]
    width = struct.unpack_from("<i", bmp_bytes, 18)[0]
    height = struct.unpack_from("<i", bmp_bytes, 22)[0]
    bpp = struct.unpack_from("<H", bmp_bytes, 28)[0]
    assert width == 2048 and abs(height) == 2048 and bpp == 1, f"Unexpected BMP: {width}x{height} {bpp}bpp"
    stride = 256  # 2048 / 8
    bottom_up = height > 0

    gx = jis1 - 0x20
    gy = jis2
    byte_x = gx * 2  # 16px = 2 bytes per row
    top_y = gy * 16

    out = bytearray(32)
    for r in range(16):
        y = top_y + r
        row_idx = (2047 - y) if bottom_up else y
        off = pixel_off + row_idx * stride + byte_x
        # anex86.bmp: 0=검정 잉크, 1=흰 배경 -> PC-98 GAIJI: 1=잉크, 0=배경 (비트 반전!)
        out[r * 2] = bmp_bytes[off] ^ 0xFF
        out[r * 2 + 1] = bmp_bytes[off + 1] ^ 0xFF
    return bytes(out)


def build_krfont16_dat(anex86_bmp_path: Path) -> bytes:
    """자모 51자가 패치된 anex86.bmp에서 KRFONT16.DAT(99,264B) 생성.
    0..2349: 완성형 한글 2,350자 (JIS 0x3021..0x487E)
    2350..3101: JIS 기호·전각영숫자·괘선·한글자모 752자 (JIS 0x2121..0x287E)"""
    bmp = anex86_bmp_path.read_bytes()
    out = bytearray()
    for j1 in range(0x30, 0x49):
        for j2 in range(0x21, 0x7F):
            out += _extract_glyph_from_anex86_bmp(bmp, j1, j2)
    for j1 in range(0x21, 0x29):
        for j2 in range(0x21, 0x7F):
            out += _extract_glyph_from_anex86_bmp(bmp, j1, j2)
    assert len(out) == TOTAL_GLYPHS * 32 == 99264
    return bytes(out)


# ---------------------------------------------------------------------------
# 2. 경량 16-bit x86 어셈블러 (순수 80186/286)
# ---------------------------------------------------------------------------
class Asm16:
    def __init__(self):
        self.buf = bytearray()
        self.labels: dict[str, int] = {}
        self.fixups: list[tuple[int, str, str]] = []  # (pos, label, kind: 'rel8'|'rel16'|'abs16')

    def here(self) -> int:
        return len(self.buf)

    def label(self, name: str):
        assert name not in self.labels, f"Duplicate label {name}"
        self.labels[name] = len(self.buf)

    def emit(self, *bs: int):
        self.buf.extend(bs)

    def raw(self, data: bytes):
        self.buf.extend(data)

    def u16(self, v: int):
        self.buf.extend(struct.pack("<H", v & 0xFFFF))

    def jcc8(self, op: int, target: str):
        self.emit(op)
        self.fixups.append((len(self.buf), target, "rel8"))
        self.emit(0)

    def jcc16(self, op2: int, target: str):
        # 8086/186/286 호환: 0x0F 0x8x 는 386 전용! 따라서 짧은 역조건 분기 + jmp rel16(E9) 사용!
        # op2 = short jcc opcode (e.g. 0x74=je -> emit 0x75 0x03 0xE9 rel16)
        self.emit(op2 ^ 1, 3, 0xE9)
        self.fixups.append((len(self.buf), target, "rel16"))
        self.u16(0)

    def jmp8(self, target: str):
        self.emit(0xEB)
        self.fixups.append((len(self.buf), target, "rel8"))
        self.emit(0)

    def jmp16(self, target: str):
        self.emit(0xE9)
        self.fixups.append((len(self.buf), target, "rel16"))
        self.u16(0)

    def call16(self, target: str):
        self.emit(0xE8)
        self.fixups.append((len(self.buf), target, "rel16"))
        self.u16(0)

    def abs16_ref(self, target: str):
        self.fixups.append((len(self.buf), target, "abs16"))
        self.u16(0)

    def resolve(self) -> bytes:
        for pos, name, kind in self.fixups:
            assert name in self.labels, f"Missing label {name}"
            tgt = self.labels[name]
            if kind == "rel8":
                diff = tgt - (pos + 1)
                assert -128 <= diff <= 127, f"rel8 overflow to {name}: {diff} (from {pos:#x} to {tgt:#x})"
                self.buf[pos] = diff & 0xFF
            elif kind == "rel16":
                diff = tgt - (pos + 2)
                struct.pack_into("<h", self.buf, pos, diff)
            elif kind == "abs16":
                struct.pack_into("<H", self.buf, pos, tgt)
        return bytes(self.buf)


# ---------------------------------------------------------------------------
# 3. 32KB GAIJI 세그먼트 빌더 (코드 + 테이블 16KB + 그림자 TVRAM/AVRAM 16KB)
# ---------------------------------------------------------------------------
# 세그먼트 내 고정 오프셋 배치 (DS = CS = gaiji_seg)
OFF_INITED       = 0x0800  # byte: 0/1
OFF_BUSY         = 0x0801  # byte: 0/1 (재진입 방지)
OFF_FONT_HANDLE  = 0x0802  # word: DOS 파일 핸들 (0xFFFF = 실패)
OFF_ORIG_INT18   = 0x0804  # dword: (off, seg)
OFF_ORIG_INT21   = 0x0808  # dword: (off, seg)
OFF_INDOS_PTR    = 0x080C  # dword: (off, seg)
OFF_SHADOW_TVRAM = 0x0810  # word: gaiji_seg + 0x400
OFF_SHADOW_AVRAM = 0x0812  # word: gaiji_seg + 0x600
OFF_EVICT_CURSOR = 0x0814  # word: 0..171 순환 축출 커서
OFF_FIRST_FLUSH  = 0x0816  # byte: 0=첫 강제 플러시, 1=변경분 비교
OFF_GAIJI_BUF    = 0x0820  # 34 bytes: [0x02, 0x02, 32B bitmap]
OFF_FNAME_1      = 0x0850  # "KRFONT16.DAT\0"
OFF_FNAME_2      = 0x0860  # "B\\KRFONT16.DAT\0"
OFF_FNAME_3      = 0x0870  # "A:\\KRFONT16.DAT\0"
OFF_CUR_KEY      = 0x0880  # word: 임시 변수 (현재 처리중인 key)
OFF_CUR_IDX      = 0x0882  # word: 임시 변수 (현재 처리중인 glyph idx)
OFF_CUR_SWAP     = 0x0884  # byte: 예비
OFF_FNAME_4      = 0x0890  # "..\\KRFONT16.DAT\0" (Nooch 3 B\ 실행 시 상위 폴더 탐색)

OFF_PREV_TVRAM   = 0x0A00  # 4,000 bytes (0x0FA0) -> ends 0x199F
OFF_PREV_AVRAM   = 0x1A00  # 4,000 bytes (0x0FA0) -> ends 0x299F
OFF_KEY_TO_SLOT  = 0x2A00  # 4,802 bytes (0x12C2) -> ends 0x3CC1 (0=없음, 1..172=slot+1)
OFF_SLOT_TO_KEY  = 0x3D00  # 344 bytes (172 * 2)  -> ends 0x3E57 (0xFFFF=비어있음)
OFF_SLOT_USED    = 0x3E80  # 172 bytes            -> ends 0x3F2B (0/1 현재 화면 사용중)
OFF_SHAD_TV_MEM  = 0x4000  # 8,192 bytes (shadow_tvram_seg:0000)
OFF_SHAD_AV_MEM  = 0x6000  # 8,192 bytes (shadow_avram_seg:0000)
SEG_TOTAL_SIZE   = 0x8000  # 32,768 bytes (0x800 paragraphs)


def build_gaiji_segment(tvram_off_var: int, conio_col_var: int = 0x646A) -> tuple[bytes, dict[str, int]]:
    """순수 80186/286 16-bit GAIJI 한글 엔진 세그먼트(32,768B) 생성.
    tvram_off_var: Borland conio의 TVRAM offset 전역변수(N1=0x2AAB, N2=0x3957, N3=0x146D).
    conio_col_var: Borland conio의 현재 컬럼 변수(N1=0x646A, N2=0xE468, N3=0x7AD6).
    반환: (32768바이트 세그먼트, 주요 라벨 오프셋 딕셔너리)."""
    a = Asm16()

    # =====================================================================
    # 0x0000: init_gaiji (FAR CALL 진입점, 호출자 DS 유지 상태!)
    #   원래 코드 `mov word ptr [tvram_off_var], 0` 을 대체하고
    #   DX = shadow_tvram_seg (CS + 0x400) 를 반환.
    # =====================================================================
    a.label("init_gaiji")
    # 1) 원래 명령 수행: mov word ptr ds:[tvram_off_var], 0
    a.emit(0xC7, 0x06)
    a.u16(tvram_off_var)
    a.u16(0x0000)

    a.emit(0x9C)  # pushf
    a.emit(0x60)  # pusha (80186+)
    a.emit(0x1E)  # push ds
    a.emit(0x06)  # push es
    a.emit(0x0E)  # push cs
    a.emit(0x1F)  # pop ds (DS = CS = gaiji_seg)
    a.emit(0xFC)  # cld

    # 이미 초기화되었으면 스킵
    a.emit(0x80, 0x3E); a.u16(OFF_INITED); a.emit(0x01)  # cmp byte [OFF_INITED], 1
    a.jcc16(0x74, "init_done")

    # shadow_tvram_seg = CS + 0x400, shadow_avram_seg = CS + 0x600
    a.emit(0x8C, 0xC8)              # mov ax, cs
    a.emit(0x05); a.u16(0x0400)     # add ax, 0x400
    a.emit(0xA3); a.u16(OFF_SHADOW_TVRAM)
    a.emit(0x05); a.u16(0x0200)     # add ax, 0x200
    a.emit(0xA3); a.u16(OFF_SHADOW_AVRAM)

    # 현재 실제 0xA000:0000..3FFF (Text 8KB + Attr 8KB = 0x2000 words) -> CS:0x4000..7FFF 복사
    a.emit(0x1E)                    # push ds
    a.emit(0x0E); a.emit(0x07)      # push cs; pop es
    a.emit(0xBF); a.u16(OFF_SHAD_TV_MEM)  # mov di, 0x4000
    a.emit(0xB8); a.u16(0xA000)     # mov ax, 0xA000
    a.emit(0x8E, 0xD8)              # mov ds, ax
    a.emit(0x31, 0xF6)              # xor si, si
    a.emit(0xB9); a.u16(0x2000)     # mov cx, 0x2000 (16KB)
    a.emit(0xF3, 0xA5)              # rep movsw
    a.emit(0x1F)                    # pop ds (DS = CS)

    # prev_tvram / prev_avram 초기 동기화 (현재 화면을 prev에 복사 -> 변경 없을 때 덮어쓰지 않음)
    a.emit(0x0E); a.emit(0x07)      # push cs; pop es
    a.emit(0xBE); a.u16(OFF_SHAD_TV_MEM)
    a.emit(0xBF); a.u16(OFF_PREV_TVRAM)
    a.emit(0xB9); a.u16(0x07D0)     # 2,000 words (80x25)
    a.emit(0xF3, 0xA5)              # rep movsw
    a.emit(0xBE); a.u16(OFF_SHAD_AV_MEM)
    a.emit(0xBF); a.u16(OFF_PREV_AVRAM)
    a.emit(0xB9); a.u16(0x07D0)
    a.emit(0xF3, 0xA5)              # rep movsw

    # slot_to_key[0..171] = 0xFFFF 초기화
    a.emit(0xBF); a.u16(OFF_SLOT_TO_KEY)
    a.emit(0xB8); a.u16(0xFFFF)
    a.emit(0xB9); a.u16(GAIJI_NUM_SLOTS)
    a.emit(0xF3, 0xAB)              # rep stosw

    # gaiji_buf[0..1] = 0x0202 설정
    a.emit(0xC7, 0x06); a.u16(OFF_GAIJI_BUF); a.u16(0x0202)

    # KRFONT16.DAT 열기 (이미 cgrom_fetch_kr에서 열렸으면 재사용!)
    a.emit(0x83, 0x3E); a.u16(OFF_FONT_HANDLE); a.emit(0xFF)  # cmp word [OFF_FONT_HANDLE], -1
    a.jcc8(0x75, "font_ready")
    a.call16("open_krfont")
    a.jcc16(0x72, "init_no_font")   # jc init_no_font (못 찾으면 원본 0xA000 유지)
    a.label("font_ready")

    # InDOS 포인터 저장 (INT 21h AH=34h -> ES:BX)
    a.emit(0xB4, 0x34)
    a.emit(0xCD, 0x21)
    a.emit(0x89, 0x1E); a.u16(OFF_INDOS_PTR)      # mov [OFF_INDOS_PTR], bx
    a.emit(0x8C, 0x06); a.u16(OFF_INDOS_PTR + 2)  # mov [OFF_INDOS_PTR+2], es

    # 기존 INT 18h 벡터 저장 (INT 21h AX=3518h -> ES:BX)
    a.emit(0xB8); a.u16(0x3518)
    a.emit(0xCD, 0x21)
    a.emit(0x89, 0x1E); a.u16(OFF_ORIG_INT18)
    a.emit(0x8C, 0x06); a.u16(OFF_ORIG_INT18 + 2)

    # 기존 INT 21h 벡터 저장 (INT 21h AX=3521h -> ES:BX)
    a.emit(0xB8); a.u16(0x3521)
    a.emit(0xCD, 0x21)
    a.emit(0x89, 0x1E); a.u16(OFF_ORIG_INT21)
    a.emit(0x8C, 0x06); a.u16(OFF_ORIG_INT21 + 2)

    # 새 INT 18h / INT 21h 벡터 설치 (DS = CS)
    a.emit(0xBA); a.abs16_ref("int18_isr")
    a.emit(0xB8); a.u16(0x2518)
    a.emit(0xCD, 0x21)

    a.emit(0xBA); a.abs16_ref("int21_isr")
    a.emit(0xB8); a.u16(0x2521)
    a.emit(0xCD, 0x21)

    a.emit(0xC6, 0x06); a.u16(OFF_INITED); a.emit(0x01)
    a.emit(0xC6, 0x06); a.u16(OFF_FIRST_FLUSH); a.emit(0x01)

    a.label("init_done")
    a.emit(0x07)  # pop es
    a.emit(0x1F)  # pop ds
    a.emit(0x61)  # popa
    a.emit(0x9D)  # popf
    # DX = shadow_tvram_seg 반환 (호출자의 mov [tvram_seg_var], dx 에 들어감)
    a.emit(0x2E, 0x8B, 0x16); a.u16(OFF_SHADOW_TVRAM)  # mov dx, cs:[OFF_SHADOW_TVRAM]
    a.emit(0xCB)  # retf

    a.label("init_no_font")
    # KRFONT16.DAT를 못 찾은 비상 시: DX = 0xA000 그대로 반환해 원본처럼 동작
    a.emit(0x07)  # pop es
    a.emit(0x1F)  # pop ds
    a.emit(0x61)  # popa
    a.emit(0x9D)  # popf
    a.emit(0xBA); a.u16(0xA000)
    a.emit(0xCB)  # retf

    # =====================================================================
    # int18_isr: PC-98 BIOS INT 18h 훅
    #   AH <= 0x04 (키보드 입력/센스) OR AH == 0x0C (텍스트 ON)
    #   OR AH == 0x0E (텍스트 시작주소) OR AH == 0x13 (커서 이동) 시 flush!
    # =====================================================================
    a.label("int18_isr")
    a.emit(0x9C)  # pushf
    # inited == 1 && busy == 0 확인
    a.emit(0x2E, 0x80, 0x3E); a.u16(OFF_INITED); a.emit(0x01)
    a.jcc8(0x75, "i18_chain")
    a.emit(0x2E, 0x80, 0x3E); a.u16(OFF_BUSY); a.emit(0x00)
    a.jcc8(0x75, "i18_chain")
    # AH 필터링
    a.emit(0x80, 0xFC, 0x04)        # cmp ah, 4
    a.jcc8(0x76, "i18_do_flush")    # jbe
    a.emit(0x80, 0xFC, 0x13)        # cmp ah, 0x13 (set cursor)
    a.jcc8(0x74, "i18_do_flush")
    a.emit(0x80, 0xFC, 0x0C)        # cmp ah, 0x0C (text display on)
    a.jcc8(0x74, "i18_do_flush")
    a.emit(0x80, 0xFC, 0x0E)        # cmp ah, 0x0E (text start addr)
    a.jcc8(0x75, "i18_chain")

    a.label("i18_do_flush")
    a.emit(0x60)  # pusha
    a.emit(0x1E)  # push ds
    a.emit(0x06)  # push es
    # InDOS == 0 확인
    a.emit(0x2E, 0xC4, 0x1E); a.u16(OFF_INDOS_PTR)  # les bx, cs:[OFF_INDOS_PTR]
    a.emit(0x26, 0x80, 0x3F, 0x00)                  # cmp byte ptr es:[bx], 0
    a.jcc8(0x75, "i18_skip")
    a.call16("flush_screen")
    a.label("i18_skip")
    a.emit(0x07)  # pop es
    a.emit(0x1F)  # pop ds
    a.emit(0x61)  # popa

    a.label("i18_chain")
    a.emit(0x9D)  # popf
    a.emit(0x2E, 0xFF, 0x2E); a.u16(OFF_ORIG_INT18)  # jmp far cs:[OFF_ORIG_INT18]

    # =====================================================================
    # int21_isr: DOS INT 21h 훅
    #   1) AH == 0x4C (종료): INT 18h/21h 원본 벡터 안전 복원 후 체인
    #   2) AH in (0x06, 0x07, 0x08, 0x0B, 0x2C): 키/타이머 폴링 시 flush!
    # =====================================================================
    a.label("int21_isr")
    a.emit(0x9C)  # pushf
    a.emit(0x80, 0xFC, 0x4C)        # cmp ah, 0x4C
    a.jcc8(0x74, "i21_exit")

    a.emit(0x2E, 0x80, 0x3E); a.u16(OFF_INITED); a.emit(0x01)
    a.jcc8(0x75, "i21_chain")
    a.emit(0x2E, 0x80, 0x3E); a.u16(OFF_BUSY); a.emit(0x00)
    a.jcc8(0x75, "i21_chain")

    a.emit(0x80, 0xFC, 0x2C)        # cmp ah, 0x2C (get time - 대기 루프)
    a.jcc8(0x74, "i21_do_flush")
    a.emit(0x80, 0xFC, 0x0B)        # cmp ah, 0x0B (kbhit)
    a.jcc8(0x74, "i21_do_flush")
    a.emit(0x80, 0xFC, 0x06)        # cmp ah, 0x06
    a.jcc8(0x72, "i21_chain")
    a.emit(0x80, 0xFC, 0x08)        # cmp ah, 0x08 (06, 07, 08)
    a.jcc8(0x77, "i21_chain")

    a.label("i21_do_flush")
    a.emit(0x60)  # pusha
    a.emit(0x1E)  # push ds
    a.emit(0x06)  # push es
    a.emit(0x2E, 0xC4, 0x1E); a.u16(OFF_INDOS_PTR)
    a.emit(0x26, 0x80, 0x3F, 0x00)
    a.jcc8(0x75, "i21_skip")
    a.call16("flush_screen")
    a.label("i21_skip")
    a.emit(0x07)  # pop es
    a.emit(0x1F)  # pop ds
    a.emit(0x61)  # popa
    a.jmp8("i21_chain")

    a.label("i21_exit")
    # 종료 전 마지막 화면 플러시 후 IVT(INT 18h, INT 21h) 원본 복원
    a.emit(0x60)  # pusha
    a.emit(0x1E)  # push ds
    a.emit(0x06)  # push es
    a.emit(0xFA)  # cli
    a.emit(0x0E); a.emit(0x1F)      # push cs; pop ds
    a.emit(0xC6, 0x06); a.u16(OFF_INITED); a.emit(0x00)
    a.emit(0x31, 0xC0)              # xor ax, ax
    a.emit(0x8E, 0xC0)              # mov es, ax
    a.emit(0xFC)                    # cld
    a.emit(0xBE); a.u16(OFF_ORIG_INT18)
    a.emit(0xBF); a.u16(0x18 * 4)   # IVT[0x18] = 0x0060
    a.emit(0xA5); a.emit(0xA5)      # movsw; movsw
    a.emit(0xBE); a.u16(OFF_ORIG_INT21)
    a.emit(0xBF); a.u16(0x21 * 4)   # IVT[0x21] = 0x0084
    a.emit(0xA5); a.emit(0xA5)      # movsw; movsw
    a.emit(0x07)  # pop es
    a.emit(0x1F)  # pop ds
    a.emit(0x61)  # popa

    a.label("i21_chain")
    a.emit(0x9D)  # popf
    a.emit(0x2E, 0xFF, 0x2E); a.u16(OFF_ORIG_INT21)  # jmp far cs:[OFF_ORIG_INT21]

    # =====================================================================
    # classify_char:
    #   입력: AX = shadow_tvram word (AL = (jis1-0x20)|bit7, AH = jis2|bit7)
    #   출력:
    #     한글/JIS기호/전각영숫자/자모인 경우: CF = 0, AX = DX = glyph idx (0..3101)
    #     ASCII / 전각공백(0x2101) / 게임외자(0x56xx/0x57xx)인 경우: CF = 1
    #   보존: SI, CX, BP, DS, ES
    # =====================================================================
    a.label("classify_char")
    a.emit(0x84, 0xE4)              # test ah, ah (ASCII면 AH == 0)
    a.jcc8(0x74, "cls_not_kr")
    a.emit(0x25); a.u16(0x7F7F)     # and ax, 0x7F7F (Borland conio 우측 반쪽 0x8080 비트 제거)
    # 전각 공백(JIS 0x2121 -> TVRAM 0x2101)은 GAIJI 슬롯을 쓰지 않고 ASCII 공백(0x0020)으로 직통 처리!
    a.emit(0x3D); a.u16(0x2101)     # cmp ax, 0x2101
    a.jcc8(0x74, "cls_not_kr")

    # 공통 AH 범위 검사: 0x21..0x7E
    a.emit(0x80, 0xFC, 0x21)        # cmp ah, 0x21
    a.jcc8(0x72, "cls_not_kr")
    a.emit(0x80, 0xFC, 0x7E)        # cmp ah, 0x7E
    a.jcc8(0x77, "cls_not_kr")

    # 1) 완성형 한글 검사: AL in 0x10..0x28
    a.emit(0x3C, 0x10)              # cmp al, 0x10
    a.jcc8(0x72, "cls_chk_sym")     # jb
    a.emit(0x3C, 0x28)              # cmp al, 0x28
    a.jcc8(0x77, "cls_not_kr")      # ja (0x56/0x57 게임 외자 등 직통!)
    # idx = (al - 0x10) * 94 + (ah - 0x21)
    a.emit(0x2C, 0x10)              # sub al, 0x10
    a.emit(0x88, 0xE3)              # mov bl, ah
    a.emit(0x80, 0xEB, 0x21)        # sub bl, 0x21
    a.emit(0xB7, 0x00)              # mov bh, 0
    a.emit(0xB4, 0x5E)              # mov ah, 94 (0x5E)
    a.emit(0xF6, 0xE4)              # mul ah -> AX = al * 94
    a.emit(0x01, 0xD8)              # add ax, bx -> AX = idx (0..2349)
    a.emit(0x89, 0xC2)              # mov dx, ax (key = idx)
    a.emit(0xF8)                    # clc
    a.emit(0xC3)                    # ret

    # 2) JIS 기호·전각영숫자·괘선·자모 검사: AL in 0x01..0x08 (JIS 0x21..0x28)
    a.label("cls_chk_sym")
    a.emit(0x3C, 0x01)              # cmp al, 0x01
    a.jcc8(0x72, "cls_not_kr")
    a.emit(0x3C, 0x08)              # cmp al, 0x08
    a.jcc8(0x77, "cls_not_kr")
    # idx = 2350 + (al - 0x01) * 94 + (ah - 0x21)
    a.emit(0x2C, 0x01)              # sub al, 0x01
    a.emit(0x88, 0xE3)              # mov bl, ah
    a.emit(0x80, 0xEB, 0x21)        # sub bl, 0x21
    a.emit(0xB7, 0x00)              # mov bh, 0
    a.emit(0xB4, 0x5E)              # mov ah, 94
    a.emit(0xF6, 0xE4)              # mul ah
    a.emit(0x01, 0xD8)              # add ax, bx
    a.emit(0x05); a.u16(NUM_SYLLABLES)  # add ax, 2350 -> idx (2350..3101)
    a.emit(0x89, 0xC2)              # mov dx, ax (key = idx)
    a.emit(0xF8)                    # clc
    a.emit(0xC3)                    # ret

    a.label("cls_not_kr")
    a.emit(0xF9)                    # stc
    a.emit(0xC3)                    # ret

    # =====================================================================
    # flush_screen:
    #   shadow_tvram(CS:0x4000) / shadow_avram(CS:0x6000) -> 실제 0xA000 / 0xA200 반영
    # =====================================================================
    a.label("flush_screen")
    a.emit(0x0E); a.emit(0x1F)      # push cs; pop ds (DS = CS)
    a.emit(0x0E); a.emit(0x07)      # push cs; pop es (ES = CS)
    a.emit(0xFC)                    # cld
    a.emit(0xC6, 0x06); a.u16(OFF_BUSY); a.emit(0x01)  # busy = 1
    a.emit(0xFB)                    # sti (DOS 디스크 읽기 인터럽트 허용!)

    # --- 고속 변경 감지 1: shadow_tvram == prev_tvram? ---
    a.emit(0xBE); a.u16(OFF_SHAD_TV_MEM)
    a.emit(0xBF); a.u16(OFF_PREV_TVRAM)
    a.emit(0xB9); a.u16(0x07D0)     # 2,000 words
    a.emit(0xF3, 0xA7)              # repe cmpsw
    a.jcc16(0x74, "fl_check_avram") # 완전히 같으면 TVRAM 처리 스킵!

    # --- Pass 1: 현재 화면에서 이미 캐시된 슬롯에 slot_used[slot] = 1 표시 ---
    a.emit(0xBF); a.u16(OFF_SLOT_USED)
    a.emit(0x31, 0xC0)              # xor ax, ax
    a.emit(0xB9); a.u16(GAIJI_NUM_SLOTS // 2)  # 86 words = 172 bytes
    a.emit(0xF3, 0xAB)              # rep stosw

    a.emit(0x31, 0xF6)              # xor si, si (byte offset 0..3998)
    a.emit(0xB9); a.u16(0x07D0)     # 2,000 cells
    a.label("fl_p1_loop")
    a.emit(0x8B, 0x84); a.u16(OFF_SHAD_TV_MEM)  # mov ax, [si + 0x4000]
    a.call16("classify_char")
    a.jcc8(0x72, "fl_p1_next")      # jc (비한글 스킵)
    # DX = key (0..4801)
    a.emit(0x89, 0xD3)              # mov bx, dx
    a.emit(0x8A, 0x87); a.u16(OFF_KEY_TO_SLOT)  # mov al, [bx + OFF_KEY_TO_SLOT]
    a.emit(0x84, 0xC0)              # test al, al
    a.jcc8(0x74, "fl_p1_next")      # jz (아직 미할당)
    a.emit(0xFE, 0xC8)              # dec al (slot 0..171)
    a.emit(0xB4, 0x00)              # mov ah, 0
    a.emit(0x89, 0xC3)              # mov bx, ax
    a.emit(0xC6, 0x87); a.u16(OFF_SLOT_USED); a.emit(0x01)  # slot_used[slot] = 1
    a.label("fl_p1_next")
    a.emit(0x83, 0xC6, 0x02)        # add si, 2
    a.emit(0xE2); a.fixups.append((len(a.buf), "fl_p1_loop", "rel8")); a.emit(0)

    # --- Pass 2: 모든 셀을 실제 0xA000에 출력 (한글은 GAIJI 매핑 + 캐시 미스 시 업로드) ---
    a.emit(0xB8); a.u16(0xA000)
    a.emit(0x8E, 0xC0)              # mov es, 0xA000 (실제 Text VRAM)
    a.emit(0x31, 0xF6)              # xor si, si
    a.emit(0xB9); a.u16(0x07D0)     # 2,000 cells

    a.label("fl_p2_loop")
    a.emit(0x8B, 0x84); a.u16(OFF_SHAD_TV_MEM)  # mov ax, [si + 0x4000]
    a.emit(0x50)                    # push ax (원본 word 보존)
    a.call16("classify_char")
    a.jcc16(0x72, "fl_p2_passthrough")  # jc -> 비한글은 원본 그대로 출력!

    # 한글/JIS기호: AX = DX = glyph_idx (0..3101, 짝/홀수 열 동일 -> 스왑 없음!)
    a.emit(0xA3); a.u16(OFF_CUR_IDX)
    a.emit(0x89, 0x16); a.u16(OFF_CUR_KEY)

    # 캐시 히트 여부 확인
    a.emit(0x89, 0xD3)              # mov bx, dx (key)
    a.emit(0x8A, 0x87); a.u16(OFF_KEY_TO_SLOT)  # mov al, [bx + OFF_KEY_TO_SLOT]
    a.emit(0x84, 0xC0)              # test al, al
    a.jcc16(0x75, "fl_p2_have_slot")  # jnz -> 이미 캐시에 있음! (AL = slot+1)

    # --- 캐시 미스: 빈 슬롯(slot_used[s] == 0) 탐색 ---
    a.emit(0x31, 0xDB)              # xor bx, bx (s = 0..171)
    a.label("fl_find_free")
    a.emit(0x80, 0xBF); a.u16(OFF_SLOT_USED); a.emit(0x00)  # cmp byte [bx + OFF_SLOT_USED], 0
    a.jcc8(0x74, "fl_got_victim")
    a.emit(0x43)                    # inc bx
    a.emit(0x81, 0xFB); a.u16(GAIJI_NUM_SLOTS)  # cmp bx, 172
    a.jcc8(0x72, "fl_find_free")

    # 비상 폴백(한 화면에 한글 172종 초과 시): 순환 커서 슬롯 재사용 (크래시 방지!)
    a.emit(0x8B, 0x1E); a.u16(OFF_EVICT_CURSOR)
    a.emit(0x89, 0xD8)              # mov ax, bx
    a.emit(0x40)                    # inc ax
    a.emit(0x3D); a.u16(GAIJI_NUM_SLOTS)
    a.jcc8(0x72, "fl_cur_ok")
    a.emit(0x31, 0xC0)              # xor ax, ax
    a.label("fl_cur_ok")
    a.emit(0xA3); a.u16(OFF_EVICT_CURSOR)

    a.label("fl_got_victim")
    # BX = 선택된 슬롯 (0..171)
    # 1) 기존에 이 슬롯에 매핑된 old_key가 있으면 key_to_slot[old_key] = 0 해제
    a.emit(0x89, 0xDF)              # mov di, bx
    a.emit(0xD1, 0xE7)              # shl di, 1
    a.emit(0x8B, 0x95); a.u16(OFF_SLOT_TO_KEY)  # mov dx, [di + OFF_SLOT_TO_KEY]
    a.emit(0x83, 0xFA, 0xFF)        # cmp dx, -1 (0xFFFF)
    a.jcc8(0x74, "fl_no_old")
    a.emit(0x89, 0xD5)              # mov bp, dx (old_key)
    a.emit(0x3E, 0xC6, 0x86); a.u16(OFF_KEY_TO_SLOT); a.emit(0x00)  # mov byte ds:[bp + OFF_KEY_TO_SLOT], 0
    a.label("fl_no_old")

    # 2) 새 매핑 등록: slot_to_key[s] = cur_key, key_to_slot[cur_key] = s+1, slot_used[s] = 1
    a.emit(0x8B, 0x16); a.u16(OFF_CUR_KEY)  # mov dx, [OFF_CUR_KEY]
    a.emit(0x89, 0x95); a.u16(OFF_SLOT_TO_KEY)  # [di + OFF_SLOT_TO_KEY] = cur_key
    a.emit(0x89, 0xD5)              # mov bp, dx
    a.emit(0x88, 0xD8)              # mov al, bl (s)
    a.emit(0xFE, 0xC0)              # inc al (s + 1)
    a.emit(0x3E, 0x88, 0x86); a.u16(OFF_KEY_TO_SLOT)  # ds:[bp + OFF_KEY_TO_SLOT] = s + 1
    a.emit(0xC6, 0x87); a.u16(OFF_SLOT_USED); a.emit(0x01)  # slot_used[s] = 1

    # 3) KRFONT16.DAT에서 32바이트 읽기 (offset = cur_idx * 32 -> CX:DX)
    a.emit(0x51)                    # push cx (Pass 2 loop counter 보존!)
    a.emit(0x53)                    # push bx (slot s 보존!)
    a.emit(0x56)                    # push si (TVRAM offset 보존!)
    a.emit(0x06)                    # push es (0xA000 보존!)

    # DX:AX = cur_idx * 32 -> CX = high word, DX = low word (INT 21h AX=4200h)
    a.emit(0xA1); a.u16(OFF_CUR_IDX)
    a.emit(0xBA); a.u16(32)
    a.emit(0xF7, 0xE2)              # mul dx -> DX:AX = cur_idx * 32
    a.emit(0x89, 0xD1)              # mov cx, dx (high word)
    a.emit(0x89, 0xC2)              # mov dx, ax (low word)
    a.emit(0x8B, 0x1E); a.u16(OFF_FONT_HANDLE)  # mov bx, [OFF_FONT_HANDLE]
    a.emit(0xB8); a.u16(0x4200)     # LSEEK from start
    a.emit(0x9C)                    # pushf
    a.emit(0xFF, 0x1E); a.u16(OFF_ORIG_INT21)  # call far [OFF_ORIG_INT21]

    # READ 32 bytes into DS:(OFF_GAIJI_BUF + 2)
    a.emit(0x8B, 0x1E); a.u16(OFF_FONT_HANDLE)
    a.emit(0xBA); a.u16(OFF_GAIJI_BUF + 2)
    a.emit(0xB9); a.u16(32)
    a.emit(0xB4, 0x3F)
    a.emit(0x9C)                    # pushf
    a.emit(0xFF, 0x1E); a.u16(OFF_ORIG_INT21)  # call far [OFF_ORIG_INT21]

    # 4) PC-98 BIOS INT 18h AH=1Ah로 GAIJI CG-RAM 업로드 (스왑 없이 원본 [L, R] 그대로!)
    #    g = s + GAIJI_BASE_SLOT (16..187)
    #    g < 94 -> DH = 0x76, DL = 0x21 + g
    #    g >= 94 -> DH = 0x77, DL = 0x21 + (g - 94)
    a.emit(0x07)                    # pop es (0xA000 복원)
    a.emit(0x5E)                    # pop si (TVRAM offset 복원)
    a.emit(0x5B)                    # pop bx (slot s 복원)
    a.emit(0x53)                    # push bx (slot s 다시 보존)
    a.emit(0x56)                    # push si
    a.emit(0x06)                    # push es

    a.emit(0x89, 0xD8)              # mov ax, bx (s)
    a.emit(0x04, GAIJI_BASE_SLOT)   # add al, 16 (g = 16..187)
    a.emit(0xB6, 0x76)              # mov dh, 0x76
    a.emit(0x3C, 0x5E)              # cmp al, 94
    a.jcc8(0x72, "fl_g_row0")
    a.emit(0x2C, 0x5E)              # sub al, 94
    a.emit(0xFE, 0xC6)              # inc dh (0x77)
    a.label("fl_g_row0")
    a.emit(0x04, 0x21)              # add al, 0x21
    a.emit(0x88, 0xC2)              # mov dl, al  (DX = JIS 0x7631..0x777E!)
    a.emit(0x8C, 0xCB)              # mov bx, cs
    a.emit(0xB9); a.u16(OFF_GAIJI_BUF)  # mov cx, OFF_GAIJI_BUF
    a.emit(0xB4, 0x1A)              # mov ah, 0x1A (Define GAIJI)
    a.emit(0xCD, 0x18)              # int 18h (busy==1이므로 즉시 원본 BIOS로 체인)

    a.emit(0x07)                    # pop es (0xA000)
    a.emit(0x5E)                    # pop si
    a.emit(0x5B)                    # pop bx (slot s)
    a.emit(0x59)                    # pop cx (Pass 2 loop counter!)
    a.emit(0x88, 0xD8)              # mov al, bl
    a.emit(0xFE, 0xC0)              # inc al (slot+1 형태로 합류)

    a.label("fl_p2_have_slot")
    # AL = slot + 1 (1..172) -> g = (AL - 1) + 16 (16..187)
    a.emit(0x04, GAIJI_BASE_SLOT - 1)  # add al, 15 -> AL = g (16..187)
    a.emit(0x88, 0xC4)              # mov ah, al
    a.emit(0xB0, 0x56)              # mov al, 0x56 (0x76 - 0x20)
    a.emit(0x80, 0xFC, 0x5E)        # cmp ah, 94
    a.jcc8(0x72, "fl_tv_row0")
    a.emit(0x80, 0xEC, 0x5E)        # sub ah, 94
    a.emit(0xFE, 0xC0)              # inc al (0x57)
    a.label("fl_tv_row0")
    a.emit(0x80, 0xC4, 0x21)        # add ah, 0x21 (AH = jis2)
    # 스택 상단의 원본 TVRAM word의 우측 반쪽 플래그(0x0080 또는 0x8080)를 정확히 보존!
    a.emit(0x5A)                    # pop dx (원본 word)
    a.emit(0x81, 0xE2); a.u16(0x8080)  # and dx, 0x8080
    a.emit(0x09, 0xD0)              # or ax, dx
    a.emit(0x26, 0x89, 0x04)        # mov word ptr es:[si], ax (실제 0xA000 쓰기!)
    a.jmp8("fl_p2_next")

    a.label("fl_p2_passthrough")
    a.emit(0x58)                    # pop ax (원본 word)
    # 전각 공백(0x2101 / 0xA181)은 폰트 없는 에뮬레이터에서 '!'로 깨지지 않도록 ASCII 공백(0x0020)으로 출력!
    a.emit(0x89, 0xC2)              # mov dx, ax
    a.emit(0x81, 0xE2); a.u16(0x7F7F)  # and dx, 0x7F7F
    a.emit(0x81, 0xFA); a.u16(0x2101)  # cmp dx, 0x2101
    a.jcc8(0x75, "fl_p2_write_raw")
    a.emit(0xB8); a.u16(0x0020)     # mov ax, 0x0020
    a.label("fl_p2_write_raw")
    a.emit(0x26, 0x89, 0x04)        # mov word ptr es:[si], ax

    a.label("fl_p2_next")
    a.emit(0x83, 0xC6, 0x02)        # add si, 2
    a.emit(0x49)                    # dec cx
    a.jcc16(0x75, "fl_p2_loop")     # jnz fl_p2_loop

    # prev_tvram = shadow_tvram 갱신
    a.emit(0x0E); a.emit(0x07)      # push cs; pop es
    a.emit(0xBE); a.u16(OFF_SHAD_TV_MEM)
    a.emit(0xBF); a.u16(OFF_PREV_TVRAM)
    a.emit(0xB9); a.u16(0x07D0)
    a.emit(0xF3, 0xA5)              # rep movsw

    # --- 고속 변경 감지 2: shadow_avram -> 실제 0xA200 복사 ---
    a.label("fl_check_avram")
    a.emit(0x0E); a.emit(0x07)      # push cs; pop es
    a.emit(0xBE); a.u16(OFF_SHAD_AV_MEM)
    a.emit(0xBF); a.u16(OFF_PREV_AVRAM)
    a.emit(0xB9); a.u16(0x07D0)
    a.emit(0xF3, 0xA7)              # repe cmpsw
    a.jcc8(0x74, "fl_done")         # 속성 VRAM 변경 없으면 스킵!

    # 실제 0xA200 복사
    a.emit(0xB8); a.u16(0xA200)
    a.emit(0x8E, 0xC0)              # mov es, 0xA200
    a.emit(0xBE); a.u16(OFF_SHAD_AV_MEM)
    a.emit(0x31, 0xFF)              # xor di, di
    a.emit(0xB9); a.u16(0x07D0)
    a.emit(0xF3, 0xA5)              # rep movsw

    # prev_avram 갱신
    a.emit(0x0E); a.emit(0x07)      # push cs; pop es
    a.emit(0xBE); a.u16(OFF_SHAD_AV_MEM)
    a.emit(0xBF); a.u16(OFF_PREV_AVRAM)
    a.emit(0xB9); a.u16(0x07D0)
    a.emit(0xF3, 0xA5)              # rep movsw

    a.label("fl_done")
    a.emit(0xC6, 0x06); a.u16(OFF_BUSY); a.emit(0x00)  # busy = 0
    a.emit(0xC3)                    # ret

    # =====================================================================
    # flush_if_ready (내부 헬퍼: 레지스터 전체 보존 + inited/busy/InDOS 확인 후 flush)
    # =====================================================================
    a.label("flush_if_ready")
    a.emit(0x9C)  # pushf
    a.emit(0x2E, 0x80, 0x3E); a.u16(OFF_INITED); a.emit(0x01)
    a.jcc8(0x75, "fir_ret")
    a.emit(0x2E, 0x80, 0x3E); a.u16(OFF_BUSY); a.emit(0x00)
    a.jcc8(0x75, "fir_ret")
    a.emit(0x60)  # pusha
    a.emit(0x1E)  # push ds
    a.emit(0x06)  # push es
    a.emit(0x2E, 0xC4, 0x1E); a.u16(OFF_INDOS_PTR)
    a.emit(0x26, 0x80, 0x3F, 0x00)
    a.jcc8(0x75, "fir_pop")
    a.call16("flush_screen")
    a.label("fir_pop")
    a.emit(0x07)  # pop es
    a.emit(0x1F)  # pop ds
    a.emit(0x61)  # popa
    a.label("fir_ret")
    a.emit(0x9D)  # popf
    a.emit(0xC3)  # ret

    # =====================================================================
    # flush_conio_hook (FAR CALL: Borland conio putch 직후 즉시 화면 반영!)
    #   원래 코드: inc word ptr [conio_col_var] ; inc bx ; inc bx (6B)
    # =====================================================================
    a.label("flush_conio_hook")
    a.emit(0xFF, 0x06); a.u16(conio_col_var)  # inc word ptr ds:[conio_col_var]
    a.emit(0x43)                              # inc bx
    a.emit(0x43)                              # inc bx
    a.call16("flush_if_ready")
    a.emit(0xCB)                              # retf

    # =====================================================================
    # flush_n1_direct_hook (FAR JMP: Nooch 1 0x09710 직접 TVRAM 출력 함수 종료 시 즉시 반영!)
    #   원래 코드: pop si ; pop es ; pop ax ; pop si ; pop bp ; retf (6B)
    # =====================================================================
    a.label("flush_n1_direct_hook")
    a.call16("flush_if_ready")
    a.emit(0x5E, 0x07, 0x58, 0x5E, 0x5D, 0xCB)  # pop si; pop es; pop ax; pop si; pop bp; retf

    # =====================================================================
    # flush_n1_wait_hook (FAR JMP: Nooch 1 0x023e8 입력/마우스 대기 루프 진입 시 즉시 반영!)
    #   원래 코드: cmp byte ptr [0x2812], 0 (5B) -> 0x023ed로 복귀 (seg 0x0000은 MZ 재배치!)
    # =====================================================================
    a.label("flush_n1_wait_hook")
    a.call16("flush_if_ready")
    a.emit(0x80, 0x3E); a.u16(0x2812); a.emit(0x00)  # cmp byte ptr [0x2812], 0
    a.emit(0xEA); a.u16(0x23ED)                      # ljmp 0x0000:0x23ED
    a.label("wait_ret_seg")
    a.u16(0x0000)                                    # MZ reloc -> load_seg!

    # =====================================================================
    # open_krfont (내부 헬퍼: DS=CS, KRFONT16.DAT 오픈 -> 성공 CF=0, 실패 CF=1)
    # =====================================================================
    a.label("open_krfont")
    for fn_off in (OFF_FNAME_1, OFF_FNAME_2, OFF_FNAME_4, OFF_FNAME_3):
        a.emit(0xBA); a.u16(fn_off)         # mov dx, fn_off
        a.emit(0xB8); a.u16(0x3D00)         # mov ax, 0x3D00
        a.emit(0xCD, 0x21)                  # int 21h
        a.jcc8(0x73, "okf_opened")          # jnc
    a.emit(0xF9)                            # stc
    a.emit(0xC3)                            # ret
    a.label("okf_opened")
    a.emit(0xA3); a.u16(OFF_FONT_HANDLE)
    a.emit(0xF8)                            # clc
    a.emit(0xC3)                            # ret

    # =====================================================================
    # cgrom_fetch_kr (내부 헬퍼: Nooch 2 / Nooch 3 그래픽 레이어 직접 폰트 리더!)
    #   입력: DS = CS = gaiji_seg, DX = JIS (DH=jis1, DL=jis2), ES:DI = 32B 출력 버퍼
    #   동작:
    #     - 0x2121(전각 공백) -> 32바이트 0 채움 (디스크 읽기 0회!)
    #     - 0x3021..0x487E(한글 2,350자) 또는 0x2122..0x287E(JIS 기호·자모 751자) ->
    #       KRFONT16.DAT에서 32B 읽어 ES:DI에 복사!
    #     - 그 외(게임 자체 외자 등) -> PC-98 하드웨어 CG-ROM(포트 A1/A3/A5/A9) 폴백!
    # =====================================================================
    a.label("cgrom_fetch_kr")
    # 1) 전각 공백(0x2121) -> 32바이트 0
    a.emit(0x81, 0xFA); a.u16(0x2121)       # cmp dx, 0x2121
    a.jcc8(0x75, "cg_chk_range")
    a.emit(0x31, 0xC0)                      # xor ax, ax
    a.emit(0xB9); a.u16(16)                 # mov cx, 16
    a.emit(0xF3, 0xAB)                      # rep stosw
    a.emit(0xC3)                            # ret

    a.label("cg_chk_range")
    # DL(jis2) 범위: 0x21..0x7E
    a.emit(0x80, 0xFA, 0x21)                # cmp dl, 0x21
    a.jcc16(0x72, "cg_hw_fallback")
    a.emit(0x80, 0xFA, 0x7E)                # cmp dl, 0x7E
    a.jcc16(0x77, "cg_hw_fallback")
    # DH(jis1) 한글 0x30..0x48?
    a.emit(0x80, 0xFE, 0x30)                # cmp dh, 0x30
    a.jcc8(0x72, "cg_chk_sym")
    a.emit(0x80, 0xFE, 0x48)                # cmp dh, 0x48
    a.jcc16(0x77, "cg_hw_fallback")
    # idx = (dh - 0x30) * 94 + (dl - 0x21)
    a.emit(0x88, 0xF0)                      # mov al, dh
    a.emit(0x2C, 0x30)                      # sub al, 0x30
    a.emit(0x88, 0xD3)                      # mov bl, dl
    a.emit(0x80, 0xEB, 0x21)                # sub bl, 0x21
    a.emit(0xB7, 0x00)                      # mov bh, 0
    a.emit(0xB4, 0x5E)                      # mov ah, 94
    a.emit(0xF6, 0xE4)                      # mul ah
    a.emit(0x01, 0xD8)                      # add ax, bx -> AX = idx (0..2349)
    a.jmp8("cg_do_read")

    a.label("cg_chk_sym")
    # DH(jis1) JIS 기호/전각영숫자/자모 0x21..0x28?
    a.emit(0x80, 0xFE, 0x21)                # cmp dh, 0x21
    a.jcc16(0x72, "cg_hw_fallback")
    a.emit(0x80, 0xFE, 0x28)                # cmp dh, 0x28
    a.jcc16(0x77, "cg_hw_fallback")
    a.emit(0x88, 0xF0)                      # mov al, dh
    a.emit(0x2C, 0x21)                      # sub al, 0x21
    a.emit(0x88, 0xD3)                      # mov bl, dl
    a.emit(0x80, 0xEB, 0x21)                # sub bl, 0x21
    a.emit(0xB7, 0x00)                      # mov bh, 0
    a.emit(0xB4, 0x5E)                      # mov ah, 94
    a.emit(0xF6, 0xE4)                      # mul ah
    a.emit(0x01, 0xD8)                      # add ax, bx
    a.emit(0x05); a.u16(NUM_SYLLABLES)      # add ax, 2350 -> AX = idx (2350..3101)

    a.label("cg_do_read")
    a.emit(0x52)                            # push dx (원본 JIS 보존 - 파일 실패 시 폴백용)
    a.emit(0x50)                            # push ax (idx 보존)
    a.emit(0x06)                            # push es
    a.emit(0x57)                            # push di
    # busy = 1 (INT 21h 훅이 설치되어 있더라도 재진입 방지)
    a.emit(0xC6, 0x06); a.u16(OFF_BUSY); a.emit(0x01)
    # 핸들이 0xFFFF이면 지연 오픈!
    a.emit(0x83, 0x3E); a.u16(OFF_FONT_HANDLE); a.emit(0xFF)
    a.jcc8(0x75, "cg_have_handle")
    a.call16("open_krfont")
    a.jcc8(0x72, "cg_open_fail")            # jc -> 파일 없음 폴백

    a.label("cg_have_handle")
    a.emit(0x5F)                            # pop di
    a.emit(0x07)                            # pop es
    a.emit(0x58)                            # pop ax (idx)
    a.emit(0x5B)                            # pop bx (원본 JIS 폐기)
    a.emit(0x06)                            # push es
    a.emit(0x57)                            # push di
    # LSEEK: CX:DX = idx * 32
    a.emit(0xBA); a.u16(32)
    a.emit(0xF7, 0xE2)                      # mul dx -> DX:AX
    a.emit(0x89, 0xD1)                      # mov cx, dx
    a.emit(0x89, 0xC2)                      # mov dx, ax
    a.emit(0x8B, 0x1E); a.u16(OFF_FONT_HANDLE)
    a.emit(0xB8); a.u16(0x4200)
    a.emit(0xCD, 0x21)
    # READ 32 bytes into CS:(OFF_GAIJI_BUF + 2)
    a.emit(0x8B, 0x1E); a.u16(OFF_FONT_HANDLE)
    a.emit(0xBA); a.u16(OFF_GAIJI_BUF + 2)
    a.emit(0xB9); a.u16(32)
    a.emit(0xB4, 0x3F)
    a.emit(0xCD, 0x21)
    a.emit(0xC6, 0x06); a.u16(OFF_BUSY); a.emit(0x00)
    a.emit(0x5F)                            # pop di
    a.emit(0x07)                            # pop es
    a.emit(0xBE); a.u16(OFF_GAIJI_BUF + 2)
    a.emit(0xB9); a.u16(16)
    a.emit(0xF3, 0xA5)                      # rep movsw (CS:buf -> ES:DI)
    a.emit(0xC3)                            # ret

    a.label("cg_open_fail")
    a.emit(0xC6, 0x06); a.u16(OFF_BUSY); a.emit(0x00)
    a.emit(0x5F)                            # pop di
    a.emit(0x07)                            # pop es
    a.emit(0x58)                            # pop ax (idx 폐기)
    a.emit(0x5A)                            # pop dx (원본 JIS 복원)

    a.label("cg_hw_fallback")
    # 원본 PC-98 하드웨어 CG-ROM 읽기 (게임 자체 외자/한자 폴백)
    a.emit(0xB0, 0x0B)                      # mov al, 0x0b
    a.emit(0xE6, 0x68)                      # out 0x68, al
    a.emit(0x88, 0xD0)                      # mov al, dl (jis2)
    a.emit(0xE6, 0xA1)                      # out 0xa1, al
    a.emit(0x88, 0xF0)                      # mov al, dh (jis1)
    a.emit(0x2C, 0x20)                      # sub al, 0x20
    a.emit(0xE6, 0xA3)                      # out 0xa3, al
    a.emit(0x30, 0xD2)                      # xor dl, dl (row 0..15)
    a.label("cg_hw_row")
    a.emit(0x88, 0xD0)                      # mov al, dl
    a.emit(0x0C, 0x20)                      # or al, 0x20 (좌측 8px)
    a.emit(0xE6, 0xA5)                      # out 0xa5, al
    a.emit(0xE4, 0xA9)                      # in al, 0xa9
    a.emit(0xAA)                            # stosb
    a.emit(0x88, 0xD0)                      # mov al, dl (우측 8px)
    a.emit(0xE6, 0xA5)                      # out 0xa5, al
    a.emit(0xE4, 0xA9)                      # in al, 0xa9
    a.emit(0xAA)                            # stosb
    a.emit(0xFE, 0xC2)                      # inc dl
    a.emit(0x80, 0xFA, 0x10)                # cmp dl, 16
    a.jcc8(0x72, "cg_hw_row")
    a.emit(0xB0, 0x0A)                      # mov al, 0x0a
    a.emit(0xE6, 0x68)                      # out 0x68, al
    a.emit(0xC3)                            # ret

    # =====================================================================
    # cgrom_read_n2 (FAR JMP 진입점: NOOCH2.EXE 0x16F88 대체!)
    #   스택: [bp+6]=jis_code(DH=jis1, DL=jis2), [bp+8]=dst_off, [bp+A]=dst_seg
    # =====================================================================
    a.label("cgrom_read_n2")
    a.emit(0x55)                            # push bp
    a.emit(0x8B, 0xEC)                      # mov bp, sp
    a.emit(0x60)                            # pusha
    a.emit(0x1E)                            # push ds
    a.emit(0x06)                            # push es
    a.emit(0xFC)                            # cld
    a.emit(0x8B, 0x56, 0x06)                # mov dx, [bp+6]
    a.emit(0xC4, 0x7E, 0x08)                # les di, [bp+8]
    a.emit(0x0E); a.emit(0x1F)              # push cs; pop ds
    a.call16("cgrom_fetch_kr")
    a.emit(0x07)                            # pop es
    a.emit(0x1F)                            # pop ds
    a.emit(0x61)                            # popa
    a.emit(0x5D)                            # pop bp
    a.emit(0xCB)                            # retf

    # =====================================================================
    # cgrom_read_n3 (FAR CALL 진입점: NK3.EXE 0x14A56에서 호출!)
    #   입력: DX = jis_code(DH=jis1, DL=jis2), ES:DI = 0x1491:0x000A (32B)
    # =====================================================================
    a.label("cgrom_read_n3")
    a.emit(0x60)                            # pusha
    a.emit(0x1E)                            # push ds
    a.emit(0x06)                            # push es
    a.emit(0xFC)                            # cld
    a.emit(0x0E); a.emit(0x1F)              # push cs; pop ds
    a.call16("cgrom_fetch_kr")
    a.emit(0x07)                            # pop es
    a.emit(0x1F)                            # pop ds
    a.emit(0x61)                            # popa
    a.emit(0xCB)                            # retf

    code = a.resolve()
    assert len(code) <= OFF_INITED, f"GAIJI code overflowed data area: {len(code):#x} > {OFF_INITED:#x}"

    seg = bytearray(SEG_TOTAL_SIZE)
    seg[: len(code)] = code
    # OFF_FONT_HANDLE 초기값 0xFFFF 설정 (init_gaiji 전 cgrom_fetch_kr 지연 오픈 지원!)
    struct.pack_into("<H", seg, OFF_FONT_HANDLE, 0xFFFF)

    # 파일명 문자열 배치
    for off, s in [
        (OFF_FNAME_1, b"KRFONT16.DAT\x00"),
        (OFF_FNAME_2, b"B\\KRFONT16.DAT\x00"),
        (OFF_FNAME_3, b"A:\\KRFONT16.DAT\x00"),
        (OFF_FNAME_4, b"..\\KRFONT16.DAT\x00"),
    ]:
        seg[off : off + len(s)] = s

    return bytes(seg), dict(a.labels)


# ---------------------------------------------------------------------------
# 4. DOS MZ EXE 패처 (Nooch 1 / Nooch 2 / Nooch 3)
# ---------------------------------------------------------------------------
# 각 EXE의 검증된 0xA000(TVRAM) / 0xA200(AVRAM) 오프셋 및 conio init 훅 위치
NOOCH1_GAIJI_SPEC = {
    "init_hook_off": 0x43E4,        # mov word ptr [0x2aab], 0 (6B)
    "tvram_off_var": 0x2AAB,
    "expected_init": bytes([0xC7, 0x06, 0xAB, 0x2A, 0x00, 0x00]),
    "conio_hook_off": 0x413A,       # inc word ptr [0x646a]; inc bx; inc bx (6B)
    "conio_col_var": 0x646A,
    "expected_conio": bytes([0xFF, 0x06, 0x6A, 0x64, 0x43, 0x43]),
    "direct_hook_off": 0x9710,      # pop si; pop es; pop ax; pop si; pop bp; retf (6B)
    "expected_direct": bytes([0x5E, 0x07, 0x58, 0x5E, 0x5D, 0xCB]),
    "wait_hook_off": 0x23E8,        # cmp byte ptr [0x2812], 0 (5B)
    "expected_wait": bytes([0x80, 0x3E, 0x12, 0x28, 0x00]),
    "tvram_sites": [
        0x7589, 0x993A, 0x993E, 0xA90C, 0xA918, 0xBE75, 0xBFD1,
        0xC5A9, 0xC7E6, 0xCEF3, 0xCEFB, 0xCF36, 0xCF3E, 0x1285E,
    ],
    "avram_sites": [
        0x7573, 0x994D, 0x9951, 0xA328, 0xA332, 0xA3BE, 0xA3C8,
        0xA92B, 0xBE91, 0xBFEA, 0xC59E, 0xC7F6, 0xCF0F, 0xCF17,
        0xCF52, 0xCF5A, 0xD26D, 0xD280, 0xD33E, 0xD351,
    ],
}

NOOCH2_GAIJI_SPEC = {
    "init_hook_off": 0x57CA,        # mov word ptr [0x3957], 0 (6B)
    "tvram_off_var": 0x3957,
    "expected_init": bytes([0xC7, 0x06, 0x57, 0x39, 0x00, 0x00]),
    "conio_hook_off": 0x54FE,       # inc word ptr [0xe468]; inc bx; inc bx (6B)
    "conio_col_var": 0xE468,
    "expected_conio": bytes([0xFF, 0x06, 0x68, 0xE4, 0x43, 0x43]),
    "direct_hook_off": None,
    "expected_direct": None,
    "cgrom_n2_off": 0x16F88,        # push bp; mov bp, sp; push ax; push bx (5B)
    "expected_cgrom_n2": bytes([0x55, 0x8B, 0xEC, 0x50, 0x53]),
    "tvram_sites": [
        0x5D38, 0x12A76, 0x185BF, 0x18F0A, 0x18F16,
    ],
    "avram_sites": [
        0x12A60, 0x185B4, 0x18F29,
    ],
}

NOOCH3_GAIJI_SPEC = {
    "init_hook_off": 0x3FBC,        # mov word ptr [0x146d], 0 (6B)
    "tvram_off_var": 0x146D,
    "expected_init": bytes([0xC7, 0x06, 0x6D, 0x14, 0x00, 0x00]),
    "conio_hook_off": 0x3CF0,       # inc word ptr [0x7ad6]; inc bx; inc bx (6B)
    "conio_col_var": 0x7AD6,
    "expected_conio": bytes([0xFF, 0x06, 0xD6, 0x7A, 0x43, 0x43]),
    "direct_hook_off": None,
    "expected_direct": None,
    "cgrom_n3_off": 0x14A56,        # push di; push ax; mov ax, cs; mov es, ax; mov di, 0x000a (9B)
    "expected_cgrom_n3": bytes([0x57, 0x50, 0x8C, 0xC8, 0x8E, 0xC0, 0xBF, 0x0A, 0x00]),
    "tvram_sites": [
        0x44AF, 0x98C3, 0x9939, 0xEA45, 0xEA5A, 0xEAB9, 0xEACE, 0xFC16,
    ],
    "avram_sites": [
        0x98B3, 0xEA6F, 0xEA84, 0xEAE3, 0xEAFA, 0xFC0E,
    ],
}


def patch_exe_gaiji(exe_bytes: bytes, spec: dict) -> bytes:
    """DOS MZ EXE에 폰트리스 GAIJI 한글 렌더링 세그먼트(32KB)를 안전하게 주입."""
    vals = list(struct.unpack_from("<14H", exe_bytes, 0))
    sig, cblp, cp, crlc, cparhdr, minalloc, maxalloc, orig_ss, sp, csum, ip, cs, lfarlc, ovno = vals
    assert sig == 0x5A4D, "Not MZ EXE"

    hdr_sz = cparhdr * 16
    orig_img = exe_bytes[hdr_sz:]

    # 1) 기대하는 원본 바이트 검증
    init_off = spec["init_hook_off"]
    assert orig_img[init_off : init_off + 6] == spec["expected_init"], (
        f"Unexpected conio init bytes at {init_off:#x}: {orig_img[init_off:init_off+6].hex()}"
    )
    conio_off = spec["conio_hook_off"]
    assert orig_img[conio_off : conio_off + 6] == spec["expected_conio"], (
        f"Unexpected conio putch bytes at {conio_off:#x}: {orig_img[conio_off:conio_off+6].hex()}"
    )
    direct_off = spec.get("direct_hook_off")
    if direct_off is not None:
        assert orig_img[direct_off : direct_off + 6] == spec["expected_direct"], (
            f"Unexpected direct TVRAM bytes at {direct_off:#x}: {orig_img[direct_off:direct_off+6].hex()}"
        )
    wait_off = spec.get("wait_hook_off")
    if wait_off is not None:
        assert orig_img[wait_off : wait_off + 5] == spec["expected_wait"], (
            f"Unexpected wait hook bytes at {wait_off:#x}: {orig_img[wait_off:wait_off+5].hex()}"
        )
    cgrom_n2_off = spec.get("cgrom_n2_off")
    if cgrom_n2_off is not None:
        assert orig_img[cgrom_n2_off : cgrom_n2_off + 5] == spec["expected_cgrom_n2"], (
            f"Unexpected N2 CG-ROM bytes at {cgrom_n2_off:#x}: {orig_img[cgrom_n2_off:cgrom_n2_off+5].hex()}"
        )
    cgrom_n3_off = spec.get("cgrom_n3_off")
    if cgrom_n3_off is not None:
        assert orig_img[cgrom_n3_off : cgrom_n3_off + 9] == spec["expected_cgrom_n3"], (
            f"Unexpected N3 CG-ROM bytes at {cgrom_n3_off:#x}: {orig_img[cgrom_n3_off:cgrom_n3_off+9].hex()}"
        )
    for off in spec["tvram_sites"]:
        val = struct.unpack_from("<H", orig_img, off)[0]
        assert val == 0xA000, f"Expected 0xA000 at {off:#x}, got {val:#06x}"
    for off in spec["avram_sites"]:
        val = struct.unpack_from("<H", orig_img, off)[0]
        assert val == 0xA200, f"Expected 0xA200 at {off:#x}, got {val:#06x}"

    # 2) 새 세그먼트 배치 (현재 SS 시작점에 32KB 추가)
    gaiji_seg = orig_ss
    shadow_tvram_seg = gaiji_seg + 0x400
    shadow_avram_seg = gaiji_seg + 0x600

    seg_bytes, labels = build_gaiji_segment(spec["tvram_off_var"], spec["conio_col_var"])
    assert len(seg_bytes) == SEG_TOTAL_SIZE

    assert len(orig_img) <= gaiji_seg * 16
    padded = bytearray(orig_img)
    padded += b"\x00" * (gaiji_seg * 16 - len(padded))
    padded += seg_bytes

    seg_paras = SEG_TOTAL_SIZE // 16  # 0x800
    new_ss = orig_ss + seg_paras

    # 3) conio init/putch 훅 + direct 훅 + TVRAM/AVRAM 리다이렉트 + 재배치 목록 수집
    new_relocs: list[int] = []  # linear offsets in image

    # init hook: lcall gaiji_seg:0x0000 ; nop
    padded[init_off : init_off + 6] = b"\x9A\x00\x00" + struct.pack("<H", gaiji_seg) + b"\x90"
    new_relocs.append(init_off + 3)

    # conio putch hook: lcall gaiji_seg:flush_conio_hook ; nop
    padded[conio_off : conio_off + 6] = (
        b"\x9A" + struct.pack("<HH", labels["flush_conio_hook"], gaiji_seg) + b"\x90"
    )
    new_relocs.append(conio_off + 3)

    # Nooch 1 direct TVRAM hook: ljmp gaiji_seg:flush_n1_direct_hook ; nop
    if direct_off is not None:
        padded[direct_off : direct_off + 6] = (
            b"\xEA" + struct.pack("<HH", labels["flush_n1_direct_hook"], gaiji_seg) + b"\x90"
        )
        new_relocs.append(direct_off + 3)

    # Nooch 1 wait/mouse poll hook: ljmp gaiji_seg:flush_n1_wait_hook (5B) + reloc on wait_ret_seg
    if wait_off is not None:
        padded[wait_off : wait_off + 5] = (
            b"\xEA" + struct.pack("<HH", labels["flush_n1_wait_hook"], gaiji_seg)
        )
        new_relocs.append(wait_off + 3)
        new_relocs.append(gaiji_seg * 16 + labels["wait_ret_seg"])

    # Nooch 2 그래픽 CG-ROM 폰트 리더(0x16F88) 훅: ljmp gaiji_seg:cgrom_read_n2 (5B)
    if cgrom_n2_off is not None:
        padded[cgrom_n2_off : cgrom_n2_off + 5] = (
            b"\xEA" + struct.pack("<HH", labels["cgrom_read_n2"], gaiji_seg)
        )
        new_relocs.append(cgrom_n2_off + 3)

    # Nooch 3 그래픽 CG-ROM 폰트 리더(0x14A56) 훅 (20B):
    #   push di; mov dx, cs; mov es, dx; mov di, 0x000a; mov dx, ax;
    #   lcall gaiji_seg:cgrom_read_n3; mov dx, 0x000a; pop di; ret
    if cgrom_n3_off is not None:
        stub = (
            b"\x57\x8C\xCA\x8E\xC2\xBF\x0A\x00\x89\xC2\x9A"
            + struct.pack("<HH", labels["cgrom_read_n3"], gaiji_seg)
            + b"\xBA\x0A\x00\x5F\xC3"
        )
        assert len(stub) == 20
        padded[cgrom_n3_off : cgrom_n3_off + 20] = stub
        new_relocs.append(cgrom_n3_off + 13)

    for off in spec["tvram_sites"]:
        struct.pack_into("<H", padded, off, shadow_tvram_seg)
        new_relocs.append(off)
    for off in spec["avram_sites"]:
        struct.pack_into("<H", padded, off, shadow_avram_seg)
        new_relocs.append(off)

    # 4) MZ 헤더 재배치 테이블 공간 확인 (부족하면 자동으로 헤더 확장!)
    reloc_end = lfarlc + crlc * 4
    need_end = reloc_end + len(new_relocs) * 4
    hdr = bytearray(exe_bytes[:hdr_sz])
    if need_end > len(hdr):
        new_hdr_sz = ((need_end + 511) // 512) * 512
        hdr += b"\x00" * (new_hdr_sz - len(hdr))
        cparhdr = new_hdr_sz // 16
        hdr_sz = new_hdr_sz

    p = reloc_end
    for lin in new_relocs:
        r_seg = (lin >> 4) & 0xFFFF
        r_off = lin & 0x0F
        struct.pack_into("<HH", hdr, p, r_off, r_seg)
        p += 4

    total_size = hdr_sz + len(padded)
    new_cp = (total_size + 511) // 512
    new_cblp = total_size % 512
    new_minalloc = max(0x200, minalloc - seg_paras) if minalloc > seg_paras else 0x200

    struct.pack_into("<H", hdr, 2, new_cblp)
    struct.pack_into("<H", hdr, 4, new_cp)
    struct.pack_into("<H", hdr, 6, crlc + len(new_relocs))
    struct.pack_into("<H", hdr, 8, cparhdr)
    struct.pack_into("<H", hdr, 10, new_minalloc)
    struct.pack_into("<H", hdr, 14, new_ss)

    return bytes(hdr) + bytes(padded)


def patch_nooch1_gaiji(exe_bytes: bytes) -> bytes:
    return patch_exe_gaiji(exe_bytes, NOOCH1_GAIJI_SPEC)


def patch_nooch2_gaiji(exe_bytes: bytes) -> bytes:
    return patch_exe_gaiji(exe_bytes, NOOCH2_GAIJI_SPEC)


def patch_nooch3_gaiji(exe_bytes: bytes) -> bytes:
    return patch_exe_gaiji(exe_bytes, NOOCH3_GAIJI_SPEC)


# ---------------------------------------------------------------------------
# 5. 내장 16-bit x86 에뮬레이터 자가검증 (실제 생성 기계어를 실행!)
# ---------------------------------------------------------------------------
def self_test(anex86_bmp: Path | None = None):
    print("[GAIJI 폰트리스 엔진 16-bit x86 자가검증 시작]")
    seg_bytes, labels = build_gaiji_segment(0x2AAB, 0x646A)
    code_end = labels["cgrom_read_n3"] + 15
    print(f"  생성된 기계어 크기: {code_end} bytes (세그먼트 전체 {len(seg_bytes):,}B)")

    # 1) Capstone 16-bit 역어셈블 검증 (386 전용 FS/GS 미사용 확인)
    try:
        from capstone import Cs, CS_ARCH_X86, CS_MODE_16
        md = Cs(CS_ARCH_X86, CS_MODE_16)
        insns = list(md.disasm(seg_bytes[:code_end], 0))
        bad_386 = [f"{i.address:#x}: {i.mnemonic} {i.op_str}" for i in insns if "fs" in i.op_str or "gs" in i.op_str]
        assert not bad_386, f"386-only reg found: {bad_386}"
        print(f"  [Capstone 16-bit 검증 통과] 총 {len(insns)}개 명령, 순수 80186/286 (FS/GS 0개)")
    except ImportError:
        print("  (capstone 미설치 - 역어셈블 단계 생략)")

    # 2) 합성 또는 실제 KRFONT16.DAT 준비
    if anex86_bmp and anex86_bmp.exists():
        krfont = build_krfont16_dat(anex86_bmp)
        print(f"  실제 anex86.bmp에서 KRFONT16.DAT 생성 완료 ({len(krfont):,}B)")
    else:
        # 각 글리프 인덱스마다 고유한 32바이트 패턴 생성 (좌측=idx>>8|0x80, 우측=idx&0xFF)
        krfont = bytearray(TOTAL_GLYPHS * 32)
        for idx in range(TOTAL_GLYPHS):
            hi = ((idx >> 8) & 0x7F) | 0x80
            lo = idx & 0xFF
            for r in range(16):
                krfont[idx * 32 + r * 2] = (hi ^ r) & 0xFF
                krfont[idx * 32 + r * 2 + 1] = (lo ^ (r << 1)) & 0xFF
        krfont = bytes(krfont)
        print(f"  합성 테스트 KRFONT16.DAT 준비 완료 ({len(krfont):,}B)")

    # 3) 16-bit x86 CPU + 가상 PC-98 메모리(1MB) + BIOS INT 18h + DOS INT 21h 시뮬레이터
    mem = bytearray(0x100000)
    CS_SEG = 0x2000
    DS_CALLER = 0x1232
    SS_SEG = 0x3000
    INDOS_SEG, INDOS_OFF = 0x0100, 0x0010
    ORIG18_SEG, ORIG18_OFF = 0xF000, 0x0180
    ORIG21_SEG, ORIG21_OFF = 0xF000, 0x0210

    # 세그먼트 로드
    mem[CS_SEG * 16 : CS_SEG * 16 + len(seg_bytes)] = seg_bytes
    # 기존 IVT 초기화
    struct.pack_into("<HH", mem, 0x18 * 4, ORIG18_OFF, ORIG18_SEG)
    struct.pack_into("<HH", mem, 0x21 * 4, ORIG21_OFF, ORIG21_SEG)
    # 가상 BIOS/DOS 스텁: INT 18h/21h 원본 진입점은 iret(0xCF) 전에 트랩 처리!
    mem[ORIG18_SEG * 16 + ORIG18_OFF] = 0xCF
    mem[ORIG21_SEG * 16 + ORIG21_OFF] = 0xCF

    gaiji_cgram: dict[int, bytes] = {}  # JIS code (0x7621..0x777E) -> 32B bitmap
    gaiji_uploads = 0
    dos_reads = 0
    file_pos = 0
    file_open = False

    def run_16(entry_seg: int, entry_ip: int, init_regs: dict) -> dict:
        nonlocal gaiji_uploads, dos_reads, file_pos, file_open
        r = {
            "ax": 0, "bx": 0, "cx": 0, "dx": 0, "si": 0, "di": 0, "bp": 0, "sp": 0x1000,
            "cs": entry_seg, "ds": DS_CALLER, "es": 0, "ss": SS_SEG, "ip": entry_ip,
            "cf": 0, "zf": 0, "sf": 0, "df": 0, "if": 1,
        }
        r.update(init_regs)

        def r8(idx):
            nm = ["ax", "cx", "dx", "bx"][idx & 3]
            return (r[nm] >> 8) if (idx & 4) else (r[nm] & 0xFF)

        def w8(idx, v):
            v &= 0xFF
            nm = ["ax", "cx", "dx", "bx"][idx & 3]
            if idx & 4: r[nm] = (r[nm] & 0x00FF) | (v << 8)
            else: r[nm] = (r[nm] & 0xFF00) | v

        r16n = ["ax", "cx", "dx", "bx", "sp", "bp", "si", "di"]
        srn = ["es", "cs", "ss", "ds"]

        def lin(seg_name, off):
            return (r[seg_name] * 16 + (off & 0xFFFF)) & 0xFFFFF

        def rd8(seg_name, off): return mem[lin(seg_name, off)]
        def rd16(seg_name, off): return struct.unpack_from("<H", mem, lin(seg_name, off))[0]
        def wr8(seg_name, off, v): mem[lin(seg_name, off)] = v & 0xFF
        def wr16(seg_name, off, v): struct.pack_into("<H", mem, lin(seg_name, off), v & 0xFFFF)
        def push16(v):
            r["sp"] = (r["sp"] - 2) & 0xFFFF
            wr16("ss", r["sp"], v)
        def pop16():
            v = rd16("ss", r["sp"])
            r["sp"] = (r["sp"] + 2) & 0xFFFF
            return v

        def fetch8():
            v = rd8("cs", r["ip"])
            r["ip"] = (r["ip"] + 1) & 0xFFFF
            return v
        def fetch16():
            v = rd16("cs", r["ip"])
            r["ip"] = (r["ip"] + 2) & 0xFFFF
            return v
        def s8(v): return v - 256 if v >= 128 else v
        def s16(v): return v - 65536 if v >= 32768 else v

        def flags_word():
            return (r["cf"] & 1) | ((r["zf"] & 1) << 6) | ((r["sf"] & 1) << 7) | ((r["if"] & 1) << 9) | ((r["df"] & 1) << 10)
        def set_flags_word(w):
            r["cf"] = w & 1; r["zf"] = (w >> 6) & 1; r["sf"] = (w >> 7) & 1; r["if"] = (w >> 9) & 1; r["df"] = (w >> 10) & 1

        def set_sz(v, bits=16):
            mask = (1 << bits) - 1
            v &= mask
            r["zf"] = 1 if v == 0 else 0
            r["sf"] = 1 if (v & (1 << (bits - 1))) else 0

        def do_cmp(a, b, bits=16):
            mask = (1 << bits) - 1
            a &= mask; b &= mask
            res = (a - b) & mask
            r["cf"] = 1 if a < b else 0
            set_sz(res, bits)

        def decode_modrm(seg_ovr):
            m = fetch8()
            mod, reg, rm = (m >> 6) & 3, (m >> 3) & 7, m & 7
            if mod == 3:
                return mod, reg, rm, None, None
            seg = seg_ovr or "ds"
            if mod == 0 and rm == 6:
                ea = fetch16()
            else:
                if rm == 0: ea = r["bx"] + r["si"]
                elif rm == 1: ea = r["bx"] + r["di"]
                elif rm == 2: ea = r["bp"] + r["si"]; seg = seg_ovr or "ss"
                elif rm == 3: ea = r["bp"] + r["di"]; seg = seg_ovr or "ss"
                elif rm == 4: ea = r["si"]
                elif rm == 5: ea = r["di"]
                elif rm == 6: ea = r["bp"]; seg = seg_ovr or "ss"
                else: ea = r["bx"]
                if mod == 1: ea += s8(fetch8())
                elif mod == 2: ea += s16(fetch16())
            return mod, reg, rm, seg, ea & 0xFFFF

        def handle_orig_int18():
            nonlocal gaiji_uploads
            ah = (r["ax"] >> 8) & 0xFF
            if ah == 0x1A:
                jis = r["dx"]
                buf_lin = r["bx"] * 16 + r["cx"]
                assert mem[buf_lin] == 2 and mem[buf_lin + 1] == 2, f"Bad GAIJI header: {mem[buf_lin:buf_lin+2].hex()}"
                gaiji_cgram[jis] = bytes(mem[buf_lin + 2 : buf_lin + 34])
                gaiji_uploads += 1

        def handle_orig_int21():
            nonlocal dos_reads, file_pos, file_open
            ah = (r["ax"] >> 8) & 0xFF
            if ah == 0x3D:
                # read asciiz filename at DS:DX
                p = lin("ds", r["dx"])
                end = mem.index(0, p)
                fn = bytes(mem[p:end]).decode("ascii")
                if fn == "KRFONT16.DAT":
                    file_open = True; file_pos = 0
                    r["ax"] = 5; r["cf"] = 0
                else:
                    r["ax"] = 2; r["cf"] = 1
            elif ah == 0x34:
                r["es"] = INDOS_SEG; r["bx"] = INDOS_OFF
            elif ah == 0x35:
                iv = r["ax"] & 0xFF
                r["bx"] = struct.unpack_from("<H", mem, iv * 4)[0]
                r["es"] = struct.unpack_from("<H", mem, iv * 4 + 2)[0]
            elif ah == 0x25:
                iv = r["ax"] & 0xFF
                struct.pack_into("<HH", mem, iv * 4, r["dx"], r["ds"])
            elif ah == 0x42:
                assert file_open and r["bx"] == 5 and (r["ax"] & 0xFF) == 0
                file_pos = (r["cx"] << 16) | r["dx"]
                r["dx"] = (file_pos >> 16) & 0xFFFF
                r["ax"] = file_pos & 0xFFFF
                r["cf"] = 0
            elif ah == 0x3F:
                assert file_open and r["bx"] == 5
                cnt = r["cx"]
                chunk = krfont[file_pos : file_pos + cnt]
                dst = lin("ds", r["dx"])
                mem[dst : dst + len(chunk)] = chunk
                file_pos += len(chunk)
                r["ax"] = len(chunk); r["cf"] = 0
                dos_reads += 1
            elif ah == 0x4C:
                pass  # exit handled cleanly

        # 반환 센티넬을 스택에 푸시
        RET_SEG, RET_IP = 0xFFFF, 0x0000
        if init_regs.get("_is_int"):
            push16(flags_word()); push16(RET_SEG); push16(RET_IP)
        elif init_regs.get("_is_far"):
            push16(RET_SEG); push16(RET_IP)
        else:
            push16(RET_IP)

        steps = 0
        while steps < 500000:
            steps += 1
            if r["ip"] == RET_IP and (r["cs"] == RET_SEG or (not init_regs.get("_is_far") and not init_regs.get("_is_int"))):
                break
            if r["cs"] == ORIG18_SEG and r["ip"] == ORIG18_OFF:
                handle_orig_int18()
                r["ip"] = pop16(); r["cs"] = pop16(); set_flags_word(pop16())
                continue
            if r["cs"] == ORIG21_SEG and r["ip"] == ORIG21_OFF:
                handle_orig_int21()
                # preserve CF from DOS call!
                cf_saved = r["cf"]
                r["ip"] = pop16(); r["cs"] = pop16(); set_flags_word(pop16())
                r["cf"] = cf_saved
                continue

            seg_ovr = None
            rep = None
            while True:
                op = fetch8()
                if op == 0x26: seg_ovr = "es"
                elif op == 0x2E: seg_ovr = "cs"
                elif op == 0x36: seg_ovr = "ss"
                elif op == 0x3E: seg_ovr = "ds"
                elif op == 0xF3: rep = "repe"
                else: break

            if op == 0x90: continue
            elif op == 0xFC: r["df"] = 0
            elif op == 0xFA: r["if"] = 0
            elif op == 0xFB: r["if"] = 1
            elif op == 0xF8: r["cf"] = 0
            elif op == 0xF9: r["cf"] = 1
            elif op == 0x9C: push16(flags_word())
            elif op == 0x9D: set_flags_word(pop16())
            elif op == 0x60:  # pusha
                sp0 = r["sp"]
                for nm in ("ax", "cx", "dx", "bx"): push16(r[nm])
                push16(sp0)
                for nm in ("bp", "si", "di"): push16(r[nm])
            elif op == 0x61:  # popa
                r["di"] = pop16(); r["si"] = pop16(); r["bp"] = pop16(); _ = pop16()
                r["bx"] = pop16(); r["dx"] = pop16(); r["cx"] = pop16(); r["ax"] = pop16()
            elif op == 0x06: push16(r["es"])
            elif op == 0x07: r["es"] = pop16()
            elif op == 0x0E: push16(r["cs"])
            elif op == 0x1E: push16(r["ds"])
            elif op == 0x1F: r["ds"] = pop16()
            elif 0x50 <= op <= 0x57: push16(r[r16n[op - 0x50]])
            elif 0x58 <= op <= 0x5F: r[r16n[op - 0x58]] = pop16()
            elif 0x40 <= op <= 0x47:
                nm = r16n[op - 0x40]; r[nm] = (r[nm] + 1) & 0xFFFF; set_sz(r[nm])
            elif 0x48 <= op <= 0x4F:
                nm = r16n[op - 0x48]; r[nm] = (r[nm] - 1) & 0xFFFF; set_sz(r[nm])
            elif 0xB0 <= op <= 0xB7: w8(op - 0xB0, fetch8())
            elif 0xB8 <= op <= 0xBF: r[r16n[op - 0xB8]] = fetch16()
            elif op == 0xA1: r["ax"] = rd16(seg_ovr or "ds", fetch16())
            elif op == 0xA3: wr16(seg_ovr or "ds", fetch16(), r["ax"])
            elif op == 0x8C:
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                val = r[srn[reg & 3]]
                if mod == 3: r[r16n[rm]] = val
                else: wr16(seg, ea, val)
            elif op == 0x8E:
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                val = r[r16n[rm]] if mod == 3 else rd16(seg, ea)
                r[srn[reg & 3]] = val
            elif op == 0x88:
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                val = r8(reg)
                if mod == 3: w8(rm, val)
                else: wr8(seg, ea, val)
            elif op == 0x8A:
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                w8(reg, r8(rm) if mod == 3 else rd8(seg, ea))
            elif op == 0x89:
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                val = r[r16n[reg]]
                if mod == 3: r[r16n[rm]] = val
                else: wr16(seg, ea, val)
            elif op == 0x8B:
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                r[r16n[reg]] = r[r16n[rm]] if mod == 3 else rd16(seg, ea)
            elif op == 0xC6:
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                imm = fetch8()
                if mod == 3: w8(rm, imm)
                else: wr8(seg, ea, imm)
            elif op == 0xC7:
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                imm = fetch16()
                if mod == 3: r[r16n[rm]] = imm
                else: wr16(seg, ea, imm)
            elif op == 0xC4:  # les
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                r[r16n[reg]] = rd16(seg, ea)
                r["es"] = rd16(seg, (ea + 2) & 0xFFFF)
            elif op == 0x86:  # xchg r8, r/m8
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                assert mod == 3
                a0, b0 = r8(reg), r8(rm); w8(reg, b0); w8(rm, a0)
            elif op == 0x31:  # xor r/m16, r16
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                assert mod == 3
                res = r[r16n[rm]] ^ r[r16n[reg]]; r[r16n[rm]] = res; r["cf"] = 0; set_sz(res)
            elif op == 0x09:  # or r/m16, r16
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                assert mod == 3
                res = r[r16n[rm]] | r[r16n[reg]]; r[r16n[rm]] = res; r["cf"] = 0; set_sz(res)
            elif op == 0x08:  # or r/m8, r8
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                assert mod == 3
                res = r8(rm) | r8(reg); w8(rm, res); r["cf"] = 0; set_sz(res, 8)
            elif op == 0x01:  # add r/m16, r16
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                assert mod == 3
                s = r[r16n[rm]] + r[r16n[reg]]; r["cf"] = 1 if s > 0xFFFF else 0; r[r16n[rm]] = s & 0xFFFF; set_sz(s)
            elif op == 0x04:  # add al, imm8
                s = (r["ax"] & 0xFF) + fetch8(); r["cf"] = 1 if s > 0xFF else 0; w8(0, s); set_sz(s, 8)
            elif op == 0x2C:  # sub al, imm8
                imm = fetch8(); a0 = r["ax"] & 0xFF; r["cf"] = 1 if a0 < imm else 0; w8(0, a0 - imm); set_sz(a0 - imm, 8)
            elif op == 0x05:  # add ax, imm16
                s = r["ax"] + fetch16(); r["cf"] = 1 if s > 0xFFFF else 0; r["ax"] = s & 0xFFFF; set_sz(s)
            elif op == 0x24:  # and al, imm8
                res = (r["ax"] & 0xFF) & fetch8(); w8(0, res); r["cf"] = 0; set_sz(res, 8)
            elif op == 0x25:  # and ax, imm16
                res = r["ax"] & fetch16(); r["ax"] = res; r["cf"] = 0; set_sz(res, 16)
            elif op == 0x0D:  # or ax, imm16
                res = r["ax"] | fetch16(); r["ax"] = res; r["cf"] = 0; set_sz(res, 16)
            elif op == 0x3C: do_cmp(r["ax"] & 0xFF, fetch8(), 8)
            elif op == 0x3D: do_cmp(r["ax"], fetch16(), 16)
            elif op == 0x84:  # test r/m8, r8
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                v = (r8(rm) if mod == 3 else rd8(seg, ea)) & r8(reg)
                r["cf"] = 0; set_sz(v, 8)
            elif op == 0xF6:
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                v = r8(rm) if mod == 3 else rd8(seg, ea)
                if reg == 0:  # test r/m8, imm8
                    res = v & fetch8(); r["cf"] = 0; set_sz(res, 8)
                elif reg == 4:  # mul r/m8
                    r["ax"] = ((r["ax"] & 0xFF) * v) & 0xFFFF
                else: raise NotImplementedError(f"0xF6/{reg}")
            elif op == 0xF7:
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                v = r[r16n[rm]] if mod == 3 else rd16(seg, ea)
                if reg == 0:  # test r/m16, imm16
                    res = v & fetch16(); r["cf"] = 0; set_sz(res, 16)
                elif reg == 4:  # mul r/m16
                    prod = r["ax"] * v
                    r["ax"] = prod & 0xFFFF; r["dx"] = (prod >> 16) & 0xFFFF
                else:
                    raise NotImplementedError(f"0xF7/{reg}")
            elif op == 0x80:
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                v = r8(rm) if mod == 3 else rd8(seg, ea)
                imm = fetch8()
                if reg == 0: res = v + imm; r["cf"] = 1 if res > 0xFF else 0
                elif reg == 4: res = v & imm; r["cf"] = 0
                elif reg == 5: res = v - imm; r["cf"] = 1 if v < imm else 0
                elif reg == 7: do_cmp(v, imm, 8); continue
                else: raise NotImplementedError(f"0x80/{reg}")
                if mod == 3: w8(rm, res)
                else: wr8(seg, ea, res)
                set_sz(res, 8)
            elif op == 0x81 or op == 0x83:
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                v = r[r16n[rm]] if mod == 3 else rd16(seg, ea)
                imm = (s8(fetch8()) & 0xFFFF) if op == 0x83 else fetch16()
                if reg == 0: res = v + imm; r["cf"] = 1 if res > 0xFFFF else 0
                elif reg == 4: res = v & imm; r["cf"] = 0
                elif reg == 6: res = v ^ imm; r["cf"] = 0
                elif reg == 7: do_cmp(v, imm, 16); continue
                else: raise NotImplementedError(f"{op:#x}/{reg}")
                if mod == 3: r[r16n[rm]] = res & 0xFFFF
                else: wr16(seg, ea, res)
                set_sz(res, 16)
            elif op == 0xD1:
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                assert mod == 3
                v = r[r16n[rm]]
                if reg == 4: r[r16n[rm]] = (v << 1) & 0xFFFF
                elif reg == 5: r[r16n[rm]] = (v >> 1) & 0xFFFF
                else: raise NotImplementedError(f"0xD1/{reg}")
            elif op == 0xFE:
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                v = r8(rm) if mod == 3 else rd8(seg, ea)
                res = (v + 1) if reg == 0 else (v - 1)
                if mod == 3: w8(rm, res)
                else: wr8(seg, ea, res)
                set_sz(res, 8)
            elif op == 0xA5:  # [rep] movsw
                cnt = r["cx"] if rep else 1
                step = -2 if r["df"] else 2
                for _ in range(cnt):
                    wr16("es", r["di"], rd16(seg_ovr or "ds", r["si"]))
                    r["si"] = (r["si"] + step) & 0xFFFF; r["di"] = (r["di"] + step) & 0xFFFF
                if rep: r["cx"] = 0
            elif op == 0xAB:  # [rep] stosw
                cnt = r["cx"] if rep else 1
                step = -2 if r["df"] else 2
                for _ in range(cnt):
                    wr16("es", r["di"], r["ax"])
                    r["di"] = (r["di"] + step) & 0xFFFF
                if rep: r["cx"] = 0
            elif op == 0xA7:  # [repe] cmpsw
                cnt = r["cx"] if rep else 1
                step = -2 if r["df"] else 2
                for _ in range(cnt):
                    do_cmp(rd16(seg_ovr or "ds", r["si"]), rd16("es", r["di"]), 16)
                    r["si"] = (r["si"] + step) & 0xFFFF; r["di"] = (r["di"] + step) & 0xFFFF
                    if rep:
                        r["cx"] = (r["cx"] - 1) & 0xFFFF
                        if r["zf"] == 0: break
            elif 0x70 <= op <= 0x7F:
                rel = s8(fetch8())
                cond = {
                    0x72: r["cf"] == 1, 0x73: r["cf"] == 0,
                    0x74: r["zf"] == 1, 0x75: r["zf"] == 0,
                    0x76: r["cf"] == 1 or r["zf"] == 1, 0x77: r["cf"] == 0 and r["zf"] == 0,
                }[op]
                if cond: r["ip"] = (r["ip"] + rel) & 0xFFFF
            elif op == 0xEB:
                rel = s8(fetch8()); r["ip"] = (r["ip"] + rel) & 0xFFFF
            elif op == 0xE9:
                rel = s16(fetch16()); r["ip"] = (r["ip"] + rel) & 0xFFFF
            elif op == 0xE2:
                rel = s8(fetch8())
                r["cx"] = (r["cx"] - 1) & 0xFFFF
                if r["cx"] != 0: r["ip"] = (r["ip"] + rel) & 0xFFFF
            elif op == 0xE8:
                rel = s16(fetch16()); push16(r["ip"]); r["ip"] = (r["ip"] + rel) & 0xFFFF
            elif op == 0xC3: r["ip"] = pop16()
            elif op == 0xCB: r["ip"] = pop16(); r["cs"] = pop16()
            elif op == 0xCD:
                iv = fetch8()
                push16(flags_word()); push16(r["cs"]); push16(r["ip"])
                r["ip"] = struct.unpack_from("<H", mem, iv * 4)[0]
                r["cs"] = struct.unpack_from("<H", mem, iv * 4 + 2)[0]
            elif op == 0xFF:
                mod, reg, rm, seg, ea = decode_modrm(seg_ovr)
                if reg == 0:  # inc r/m16
                    v = (r[r16n[rm]] if mod == 3 else rd16(seg, ea)) + 1
                    if mod == 3: r[r16n[rm]] = v & 0xFFFF
                    else: wr16(seg, ea, v)
                    set_sz(v, 16)
                elif reg == 3:  # call far [m]
                    push16(r["cs"]); push16(r["ip"])
                    r["ip"] = rd16(seg, ea); r["cs"] = rd16(seg, (ea + 2) & 0xFFFF)
                elif reg == 5:  # jmp far [m]
                    r["ip"] = rd16(seg, ea); r["cs"] = rd16(seg, (ea + 2) & 0xFFFF)
                else: raise NotImplementedError(f"0xFF/{reg}")
            else:
                raise NotImplementedError(f"Opcode {op:#04x} at {r['cs']:#x}:{r['ip']-1:#x}")
        return r

    # --- 테스트 1: init_gaiji 실행 ---
    mem[DS_CALLER * 16 + 0x2AAB] = 0x99
    res = run_16(CS_SEG, labels["init_gaiji"], {"_is_far": True})
    assert struct.unpack_from("<H", mem, DS_CALLER * 16 + 0x2AAB)[0] == 0
    assert res["dx"] == CS_SEG + 0x400, f"Expected shadow_tvram {CS_SEG+0x400:#x}, got {res['dx']:#x}"
    assert struct.unpack_from("<HH", mem, 0x18 * 4) == (labels["int18_isr"], CS_SEG)
    assert struct.unpack_from("<HH", mem, 0x21 * 4) == (labels["int21_isr"], CS_SEG)
    print("  [1/6] init_gaiji() 통과 (shadow_tvram 반환, KRFONT16.DAT 오픈, INT 18h/21h 훅 설치)")

    # helper: shadow_tvram에 문자열(PC-98 JIS) 쓰기
    SHAD_TV = (CS_SEG + 0x400) * 16
    SHAD_AV = (CS_SEG + 0x600) * 16
    REAL_TV = 0xA0000
    REAL_AV = 0xA2000

    def write_tv_kanji(col: int, jis1: int, jis2: int, right_mask: int = 0x8080):
        # Borland C conio는 우측 반쪽에 or ax, 0x8080을 사용!
        w_left = ((jis2 & 0xFF) << 8) | (jis1 - 0x20)
        w_right = w_left | right_mask
        struct.pack_into("<HH", mem, SHAD_TV + col * 2, w_left, w_right)

    def write_tv_ascii(col: int, ch: str):
        struct.pack_into("<H", mem, SHAD_TV + col * 2, ord(ch))

    # --- 테스트 2: 혼합 화면 (ASCII + 전각공백 + JIS기호【 + 짝수/홀수 한글 + 자모 + 게임외자 0x7621) ---
    write_tv_ascii(0, "A")
    write_tv_kanji(2, 0x21, 0x21)   # 　 (전각 공백 -> ASCII 0x0020 직통!)
    write_tv_kanji(4, 0x21, 0x5A)   # 【 (JIS 기호 -> GAIJI 슬롯 매핑!)
    write_tv_kanji(6, 0x30, 0x21)   # 가 (짝수 컬럼 col=6)
    write_tv_kanji(9, 0x30, 0x21)   # 가 (홀수 컬럼 col=9 -> 짝수와 동일 슬롯 공유, 스왑 없음!)
    write_tv_kanji(12, 0x28, 0x21)  # ㄱ (조합용 자모 col=12 -> idx = 2350 + 7*94 + 0 = 3008)
    write_tv_kanji(14, 0x76, 0x21)  # 게임 자체 외자 0x7621 (직통 보존!)
    struct.pack_into("<H", mem, SHAD_AV + 6 * 2, 0x00E1)

    # Borland conio putch 즉시 플러시 훅(flush_conio_hook)으로 트리거!
    struct.pack_into("<H", mem, DS_CALLER * 16 + 0x646A, 10)
    res_c = run_16(CS_SEG, labels["flush_conio_hook"], {"_is_far": True, "bx": 0x0020})
    assert struct.unpack_from("<H", mem, DS_CALLER * 16 + 0x646A)[0] == 11
    assert res_c["bx"] == 0x0022

    # 검증: ASCII, 전각공백->0x0020, 게임외자 0x7621 직통; 【/가/ㄱ은 GAIJI 매핑 + 짝/홀수 동일 슬롯!
    assert struct.unpack_from("<H", mem, REAL_TV + 0 * 2)[0] == ord("A")
    assert struct.unpack_from("<HH", mem, REAL_TV + 2 * 2) == (0x0020, 0x0020)  # 전각공백 -> 공백!
    assert struct.unpack_from("<H", mem, REAL_TV + 14 * 2)[0] == 0x2156        # 게임 외자 0x7621 직통
    assert struct.unpack_from("<H", mem, REAL_AV + 6 * 2)[0] == 0x00E1         # 속성 VRAM 동기화 확인

    w_sym_l, w_sym_r = struct.unpack_from("<HH", mem, REAL_TV + 4 * 2)
    w_even_l, w_even_r = struct.unpack_from("<HH", mem, REAL_TV + 6 * 2)
    w_odd_l, w_odd_r = struct.unpack_from("<HH", mem, REAL_TV + 9 * 2)
    w_jamo_l, w_jamo_r = struct.unpack_from("<HH", mem, REAL_TV + 12 * 2)
    assert (w_sym_l & 0x7F) == 0x56 and (w_sym_l >> 8) == 0x31 and w_sym_r == (w_sym_l | 0x8080)
    assert (w_even_l & 0x7F) == 0x56 and (w_even_l >> 8) == 0x32 and w_even_r == (w_even_l | 0x8080)
    assert w_odd_l == w_even_l and w_odd_r == w_even_r, "Odd column must share exact same unswapped GAIJI slot!"
    assert (w_jamo_l & 0x7F) == 0x56 and (w_jamo_l >> 8) == 0x33 and w_jamo_r == (w_jamo_l | 0x8080)
    assert gaiji_uploads == 3 and dos_reads == 3

    # 비트맵 검증 (스왑 없음 + JIS 기호【 + 자모 ㄱ 정확 매핑!)
    sym_idx = NUM_SYLLABLES + (0x21 - 0x21) * 94 + (0x5A - 0x21)
    jamo_idx = NUM_SYLLABLES + (0x28 - 0x21) * 94 + (0x21 - 0x21)
    assert gaiji_cgram[0x7631] == krfont[sym_idx * 32 : (sym_idx + 1) * 32]
    assert gaiji_cgram[0x7632] == krfont[0:32]
    assert gaiji_cgram[0x7633] == krfont[jamo_idx * 32 : (jamo_idx + 1) * 32]
    print("  [2/6] 혼합 출력 + 전각공백->공백 + JIS기호【 + 짝/홀수 무반전 동일슬롯 + 자모(ㄱ) + 게임외자(0x7621) 통과")

    # --- 테스트 3: 변경 없을 때 고속 스킵 (디스크 읽기/업로드 0회) ---
    run_16(CS_SEG, labels["int18_isr"], {"_is_int": True, "ax": 0x1300})
    assert gaiji_uploads == 3 and dos_reads == 3
    print("  [3/6] 변경 없음 고속 스킵 통과 (추가 읽기/업로드 0회)")

    # --- 테스트 4: 화면 교체 & 슬롯 자동 회수/재사용 (총 250종 한글 순차 출력 > 172 슬롯) ---
    # 1차 화면: 150종 한글
    mem[SHAD_TV : SHAD_TV + 4000] = b"\x20\x00" * 2000
    for k in range(150):
        j1 = 0x30 + (k // 94)
        j2 = 0x21 + (k % 94)
        write_tv_kanji(k * 2, j1, j2)
    run_16(CS_SEG, labels["int21_isr"], {"_is_int": True, "ax": 0x2C00})
    # 2차 화면: 완전히 다른 150종 한글 (이전 150개 슬롯이 자동으로 해제·재사용되어야 함!)
    mem[SHAD_TV : SHAD_TV + 4000] = b"\x20\x00" * 2000
    for k in range(150):
        idx = 200 + k
        j1 = 0x30 + (idx // 94)
        j2 = 0x21 + (idx % 94)
        write_tv_kanji(k * 2, j1, j2)
    run_16(CS_SEG, labels["int18_isr"], {"_is_int": True, "ax": 0x0100})
    # 2차 화면의 모든 150글자가 실제 CG-RAM에 정확한 비트맵으로 올라가 있는지 전수 검증!
    for k in range(150):
        idx = 200 + k
        w_l, w_r = struct.unpack_from("<HH", mem, REAL_TV + k * 4)
        assert w_r == (w_l | 0x8080)
        jis = (((w_l & 0x7F) + 0x20) << 8) | (w_l >> 8)
        assert 0x7631 <= jis <= 0x777E, f"Bad GAIJI code {jis:#x}"
        assert gaiji_cgram[jis] == krfont[idx * 32 : (idx + 1) * 32], f"Wrong glyph for idx={idx}"
    print("  [4/6] 화면 전환 300종 한글 동적 슬롯 회수·재사용 150/150 글리프 전수 일치 통과")

    # --- 테스트 5: 극한 테스트 (단일 화면에 한글 190종 > 172 슬롯 -> 크래시 없이 순환 축출) ---
    mem[SHAD_TV : SHAD_TV + 4000] = b"\x20\x00" * 2000
    for k in range(190):
        idx = 400 + k
        write_tv_kanji(k * 2, 0x30 + (idx // 94), 0x21 + (idx % 94))
    run_16(CS_SEG, labels["int18_isr"], {"_is_int": True, "ax": 0x0000})
    print("  [5/6] 단일 화면 190종 초과 시 비상 순환 축출(무크래시) 통과")

    # --- 테스트 6: INT 21h AH=4Ch 프로그램 종료 시 IVT 안전 복원 ---
    run_16(CS_SEG, labels["int21_isr"], {"_is_int": True, "ax": 0x4C00})
    assert struct.unpack_from("<HH", mem, 0x18 * 4) == (ORIG18_OFF, ORIG18_SEG)
    assert struct.unpack_from("<HH", mem, 0x21 * 4) == (ORIG21_OFF, ORIG21_SEG)
    # --- 테스트 7: Nooch 2 그래픽 CG-ROM 리더 (cgrom_read_n2) 단독 호출 검증 (init_gaiji 없이 지연 오픈!) ---
    # 새 세그먼트 리로드 (OFF_FONT_HANDLE == 0xFFFF 상태)
    mem[CS_SEG * 16 : CS_SEG * 16 + len(seg_bytes)] = seg_bytes
    file_open = False
    dst_seg, dst_off = 0x4000, 0x0100
    # 스택에 [dst_seg, dst_off, jis] 푸시 (cdecl far call: [bp+6]=jis, [bp+8]=dst_off, [bp+A]=dst_seg)
    def call_cgrom_n2(jis: int):
        sp0 = 0x0F00
        struct.pack_into("<HHH", mem, SS_SEG * 16 + sp0, jis, dst_off, dst_seg)
        run_16(CS_SEG, labels["cgrom_read_n2"], {"_is_far": True, "sp": sp0})
        return bytes(mem[dst_seg * 16 + dst_off : dst_seg * 16 + dst_off + 32])

    assert call_cgrom_n2(0x3021) == krfont[0:32], "N2 CG-ROM '가' mismatch!"
    sym_idx = NUM_SYLLABLES + (0x21 - 0x21) * 94 + (0x5A - 0x21)
    assert call_cgrom_n2(0x215A) == krfont[sym_idx * 32 : (sym_idx + 1) * 32], "N2 CG-ROM '【' mismatch!"
    assert call_cgrom_n2(0x2121) == b"\x00" * 32, "N2 CG-ROM fullwidth space must be 32 zero bytes!"
    print("  [7/8] Nooch 2 그래픽 CG-ROM 훅(cgrom_read_n2) 지연 오픈 + 한글/기호/전각공백 통과")

    # --- 테스트 8: Nooch 3 그래픽 CG-ROM 리더 (cgrom_read_n3) 검증 ---
    def call_cgrom_n3(jis: int):
        run_16(CS_SEG, labels["cgrom_read_n3"], {"_is_far": True, "dx": jis, "es": dst_seg, "di": dst_off})
        return bytes(mem[dst_seg * 16 + dst_off : dst_seg * 16 + dst_off + 32])

    ge_idx = (0x30 - 0x30) * 94 + (0x54 - 0x21)  # '게'
    assert call_cgrom_n3(0x3054) == krfont[ge_idx * 32 : (ge_idx + 1) * 32], "N3 CG-ROM '게' mismatch!"
    assert call_cgrom_n3(0x2821) == krfont[jamo_idx * 32 : (jamo_idx + 1) * 32], "N3 CG-ROM 'ㄱ' mismatch!"
    assert call_cgrom_n3(0x2121) == b"\x00" * 32, "N3 CG-ROM fullwidth space must be 32 zero bytes!"
    print("  [8/8] Nooch 3 그래픽 CG-ROM 훅(cgrom_read_n3) 한글/자모/전각공백 통과")
    print("[GAIJI + CG-ROM 폰트리스 엔진 자가검증 8/8 완벽 통과!]")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--bmp", type=Path, default=None, help="테스트용 anex86.bmp 경로")
    args = ap.parse_args()
    if args.self_test:
        self_test(args.bmp)
