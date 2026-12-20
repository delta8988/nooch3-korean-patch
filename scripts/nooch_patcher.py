#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
nooch_patcher.py - Nooch 1 / 2 / 3 (PC-98, Bonbeebonbon) 한글패치 HDI 자동 빌더

기능:
- Nooch 1 (`SEEN1..88.TXT`), Nooch 2 (`SEEN001..140.TXT`), Nooch 3 (`SEEN_A.TXT` 116개 씬 LZSS)
  원본 스크립트를 정밀 디코딩 -> 번역 대사집(`Nooch1/2/3_대사_KR.txt`) 매칭 ->
  PC-98 공용 한글 폰트 Shift-JIS(anex86.bmp 표준)로 안전 인코딩 ->
  원본 부팅 구조(NEC IPL + MS-DOS 6.20 + FAT12)를 보존한 새 부팅 가능 `.hdi` 이미지 생성!
- 모든 LZSS 압축 결과는 생성 즉시 복원 자가검증(round-trip assert) 수행.
- 에뮬레이터용 공용 한글 폰트(`anex86.bmp` 등) 및 `사용법.txt` 자동 패키징.

사용 예:
  python nooch_patcher.py --game 1 --orig-hdi "D:\\Nooch\\작업대상\\Nooch 1.hdi" --src-txt D:\\Nooch\\Nooch1_대사.txt --kr-txt D:\\Nooch\\hanpatch\\Nooch1_대사_KR.txt --out-hdi "D:\\Nooch\\한글패치_결과\\Nooch 1 (한글패치).hdi"
  python nooch_patcher.py --game all
"""

import argparse
import json
import os
import re
import struct
import sys
import zipfile
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import build_hdi
import gaiji_font_patch
import hangul_name_patch
import n1_codec
import n2_sidebar_patch
import nooch_extra_translations
import pc98_korean

DEFAULT_PROTAG_KR = "우메치요"  # 원문 梅千代 발음
DEFAULT_FONT_BMP = (
    Path(r"D:\Project\Nooch\한글패치_결과\anex86.bmp")
    if Path(r"D:\Project\Nooch\한글패치_결과\anex86.bmp").exists()
    else Path(r"D:\Nooch\한글패치_결과\anex86.bmp")
)


def _load_krfont16_bytes() -> bytes:
    if not DEFAULT_FONT_BMP.exists():
        raise FileNotFoundError(f"KRFONT16.DAT 생성용 폰트 BMP가 없습니다: {DEFAULT_FONT_BMP}")
    return gaiji_font_patch.build_krfont16_dat(DEFAULT_FONT_BMP)


def _patch_n1_text_map_default_name(tm_bytes: bytes) -> bytes:
    """Nooch 1 TEXT.MAP / TEXT.ORG 첫 줄 기본 주인공 이름(梅千代) -> 우메치요(16B 고정) 교체."""
    assert len(tm_bytes) >= 19 and tm_bytes[0:2] == b"p\x00" and tm_bytes[18:19] == b"\n", (
        f"Unexpected TEXT.MAP header: {tm_bytes[:20]!r}"
    )
    kr_name = pc98_korean.encode_pc98_korean(DEFAULT_PROTAG_KR)
    assert len(kr_name) <= 15
    slot16 = kr_name + b"\x00" + b" " * (15 - len(kr_name))
    assert len(slot16) == 16
    return tm_bytes[:2] + slot16 + tm_bytes[18:]

HAS_JP_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]")
SPEAKER_TAG_RE = re.compile(r"【([^】]+)】")

# 1글자 메뉴/단어 중 대사집에서 누락될 수 있는 자주 쓰이는 PC-98 한자 폴백
SINGLE_KANJI_FALLBACK = {
    "声": "목소리", "音": "소리", "男": "남자", "女": "여자", "人": "사람",
    "右": "오른쪽", "左": "왼쪽", "上": "위", "下": "아래", "前": "앞", "後": "뒤",
    "中": "안", "外": "밖", "奥": "안쪽", "横": "옆", "床": "바닥", "壁": "벽",
    "窓": "창문", "扉": "문", "机": "책상", "箱": "상자", "鍵": "열쇠", "本": "책",
    "紙": "종이", "服": "옷", "髪": "머리", "顔": "얼굴", "目": "눈", "口": "입",
    "手": "손", "足": "발", "胸": "가슴", "腰": "허리", "尻": "엉덩이", "体": "몸",
    "光": "빛", "影": "그림자", "絵": "그림", "鏡": "거울", "水": "물", "酒": "술",
    "火": "불", "木": "나무", "石": "돌", "道": "길", "橋": "다리", "車": "차",
    "船": "배", "家": "집", "店": "가게", "街": "거리", "森": "숲", "山": "산",
    "海": "바다", "空": "하늘", "夜": "밤", "朝": "아침", "昼": "낮", "穴": "구멍",
    "皿": "접시", "薬": "약", "銃": "총", "剣": "검", "金": "돈",
    "舌": "혀", "肩": "어깨", "魚": "물고기", "毛": "털", "草": "풀",
    "月": "달", "舟": "배", "者": "녀석",
}


# ---------------------------------------------------------------------------
# 공통 유틸리티: 번역 테이블 로드, 용어집 화자 정리, HDI FAT12 재빌드
# ---------------------------------------------------------------------------
def load_glossary(path: Path | None) -> dict[str, str]:
    if not path or not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    return {str(k): str(v) for k, v in data.items() if str(v).strip()}


def clean_korean_line(kr: str, glossary: dict[str, str]) -> str:
    """번역문 내 미번역 【일본어화자】 잔존 정리 및 따옴표 보정"""
    if glossary:
        # 모델이 화자명 일부만 반쯤 번역한 잔존 패턴 보정
        kr = kr.replace("【피リル】", "【피릴】").replace("【쇼コ】", "【쇼코】").replace("【레ミー】", "【레미】")
        def _repl_speaker(m: re.Match) -> str:
            inner = m.group(1)
            if inner in glossary:
                return f"【{glossary[inner]}】"
            for jp, ko in sorted(glossary.items(), key=lambda kv: -len(kv[0])):
                if jp in inner:
                    inner = inner.replace(jp, ko)
            return f"【{inner}】"
        kr = SPEAKER_TAG_RE.sub(_repl_speaker, kr)
    return kr


def load_translation_maps(
    src_txt: Path,
    kr_txt: Path | None,
    glossary: dict[str, str],
) -> tuple[dict[str, dict[str, str]], dict[str, str]]:
    """원본 대사집과 번역 대사집에서 (섹션별 매핑, 전역 매핑) 구축"""
    src_lines = src_txt.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    if kr_txt and kr_txt.exists():
        kr_lines = kr_txt.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    else:
        kr_lines = list(src_lines)

    if len(kr_lines) < len(src_lines):
        kr_lines += src_lines[len(kr_lines) :]

    sec_maps: dict[str, dict[str, str]] = {}
    global_map: dict[str, str] = {}
    cur_sec = None

    for s_line, k_line in zip(src_lines, kr_lines):
        st = s_line.strip()
        if st.startswith("===") and st.endswith("==="):
            cur_sec = st.strip("= ").strip()
            sec_maps.setdefault(cur_sec, {})
            continue
        if not st or st.startswith(";"):
            continue
        cleaned = clean_korean_line(k_line, glossary)
        # 실제로 번역된 줄(원문과 다르거나 일본어가 없는 줄)만 패치 대상으로 등록
        if cleaned != s_line or not HAS_JP_RE.search(cleaned):
            if cur_sec is not None:
                sec_maps[cur_sec].setdefault(s_line, cleaned)
                # Nooch 3 추출 시 끝 깨진 문자(\ufffd) 보정 키도 함께 등록
                if "\ufffd" in s_line:
                    sec_maps[cur_sec].setdefault(s_line.replace("\ufffd", ""), cleaned.replace("\ufffd", ""))
            global_map.setdefault(s_line, cleaned)
            if "\ufffd" in s_line:
                global_map.setdefault(s_line.replace("\ufffd", ""), cleaned.replace("\ufffd", ""))

    # 추가 보정 번역(extra_translations.json) 병합 (바이너리에서 직접 추출된 잔여 문장들)
    extra_path = (kr_txt.parent / "extra_translations.json") if kr_txt else None
    if extra_path and extra_path.exists():
        extra_data = json.loads(extra_path.read_text(encoding="utf-8-sig"))
        for k, v in extra_data.items():
            if k and v:
                cleaned_v = clean_korean_line(str(v), glossary)
                global_map[str(k)] = cleaned_v
                for sm in sec_maps.values():
                    if str(k) in sm:
                        sm[str(k)] = cleaned_v

    return sec_maps, global_map


def read_hdi_all_files(hdi_path: Path):
    d = hdi_path.read_bytes()
    try:
        tpl = build_hdi.Template(str(hdi_path))
        img = d[tpl.hs :]
        _, walk = build_hdi.read_fat_volume(img, tpl.cylbytes)
        items = list(walk())
        return tpl, items
    except Exception:
        hs = struct.unpack_from("<I", d, 8)[0]
        ss, sp, hd = struct.unpack_from("<3I", d, 16)
        cylbytes = ss * sp * hd
        poff = None
        pt_rel_used, pt_idx_used, sc_used = None, 0, 1
        for pt_rel in ([ss, 512] if ss != 512 else [ss]):
            pt_off = hs + pt_rel
            for i in range(16):
                e = d[pt_off + i * 32 : pt_off + (i + 1) * 32]
                if len(e) < 32 or e[0] == 0:
                    continue
                if (e[0] & 0x7F) in (0x01, 0x04, 0x06, 0x10, 0x11, 0x20, 0x21, 0x22, 0x31):
                    sc = struct.unpack_from("<H", e, 10)[0]
                    cand = hs + (sc * hd + e[9]) * sp * ss + e[8] * ss
                    if cand + 64 <= len(d) and d[cand] in (0xEB, 0xE9):
                        poff, pt_rel_used, pt_idx_used, sc_used = cand, pt_rel, i, sc
                        break
            if poff is not None:
                break
        if poff is None:
            poff = hs + cylbytes
        tpl = build_hdi.UniversalTemplate.from_disk_image(d, hs, ss, sp, hd, poff, pt_rel_used, pt_idx_used, sc_used)
        _, walk = build_hdi.read_fat_volume(d, poff)
        return tpl, list(walk())


def rebuild_hdi_with_replacements(
    orig_hdi: Path,
    replacements: dict[str, bytes],
    out_hdi: Path,
    label: str,
    free_mb: int = 2,
) -> None:
    """원본 부팅 가능 HDI의 모든 파일/디렉터리를 보존하고 replacements(대문자 경로 키)만 교체하여 새 HDI 빌드"""
    tpl, items = read_hdi_all_files(orig_hdi)
    norm_repl = {k.replace("/", "\\").lstrip("\\").upper(): v for k, v in replacements.items()}

    root = build_hdi.Node("")
    # 시스템 파일 최우선 배치 (부트섹터 요구사항: 클러스터 2부터 연속 배치)
    sys_names = {"IO.SYS", "MSDOS.SYS", "COMMAND.COM", "HIMEM.SYS"}
    for f in tpl.sysfiles:
        root.add(build_hdi.Node(f["path"], f["entry"], f["data"]))

    replaced_count = 0
    seen_keys: set[str] = set()
    for item in items:
        rel = item["path"]
        key = rel.upper()
        if item["kind"] == "D":
            parts = rel.split("\\")
            cur = root
            for p in parts:
                cur = cur.mkdir(p)
            continue
        if "\\" not in rel and key in sys_names:
            continue

        seen_keys.add(key)
        data = item["data"]
        if key in norm_repl:
            data = norm_repl[key]
            replaced_count += 1

        parts = rel.split("\\")
        cur = root
        for dname in parts[:-1]:
            cur = cur.mkdir(dname)
        cur.add(build_hdi.Node(parts[-1], item["entry"], data))

    # 신규 추가 파일(예: KRFONT16.DAT, NAME.DAT 등)도 자동 삽입
    added_count = 0
    for key, data in norm_repl.items():
        if key in seen_keys:
            continue
        parts = key.split("\\")
        cur = root
        for dname in parts[:-1]:
            cur = cur.mkdir(dname)
        cur.add(build_hdi.Node(parts[-1], build_hdi.make_entry(parts[-1], 0x20, 0, len(data)), data))
        added_count += 1

    out_hdi.parent.mkdir(parents=True, exist_ok=True)
    build_hdi.build_hdi(tpl, root, str(out_hdi), label, free_mb=free_mb)
    print(f"  [HDI 빌드 완료] 교체 {replaced_count}개 / 추가 {added_count}개 -> {out_hdi}")


# ---------------------------------------------------------------------------
# 공통 텍스트 치환기 (Nooch 1 / Nooch 2 공용: 제어코드/ASCII 보존, 일본어 구간만 치환)
# ---------------------------------------------------------------------------
def _encode_cmd_segment(seg: str, esc4_mode: bool = True) -> bytes:
    """ASCII 명령어/구문 문자열을 바이트로 복원 (\x04XX 마커 복원 포함)"""
    out = bytearray()
    i = 0
    n = len(seg)
    while i < n:
        if esc4_mode and seg[i] == "\x04" and i + 2 < n:
            val = int(seg[i + 1 : i + 3], 16)
            out.append(0x04)
            out.append(val)
            i += 3
        else:
            ch = seg[i]
            if ord(ch) < 0x80:
                out.append(ord(ch))
            else:
                out += ch.encode("cp932", errors="replace")
            i += 1
    return bytes(out)


def _split_and_patch_text_stream(
    decoded_str: str,
    sec_map: dict[str, str],
    global_map: dict[str, str],
    var_placeholder: str,
    var_token: bytes,
    esc4_mode: bool = True,
) -> tuple[bytes, int, int]:
    """디코딩된 Nooch 1/2 스크립트 문자열에서 일본어 대사/메뉴 구간을 찾아
    번역된 PC-98 한글 Shift-JIS 바이트로 교체 (모든 ASCII 명령어/제어문 100% 보존).
    """
    # 전략: 긴 문자열 우선 매칭이 아니라, 스크립트 구조상 실제 대사 텍스트 구간을 정확히 분리!
    # Nooch 1/2의 스크립트 명령어(ASCII 제어 시퀀스)를 기준으로 비-ASCII 텍스트 구간을 분리:
    # - 괄호 명령어: `(...)` (내부에 중첩 괄호 1단계 허용, 예 `(@(ITEM[027]!002)*)`), `{(...)}`, `*Rt*T`, `*RT*`, `*R*`, `\r`, `\n`, 순수 ASCII 줄
    # 주의: `(T1<텍스트>*Rt*T<텍스트>*RT*)`, `(T<텍스트>*RT*)`, `(B1*<텍스트>*)` 안에도 대사가 들어있음!
    # 따라서 가장 정확하고 버그가 없는 방법:
    # 1) decoded_str에서 실제로 존재하는 비-ASCII(일본어 포함) 연속 텍스트 런을 추출
    #    (단, 괄호 `(` `)` `*` `{` `}` `\r` `\n` `\x04` 은 경계로 취급하되, 대사 내부에 ASCII 영숫자 `IQ180` 등이 나올 수 있음)
    # 2) 사실 `sec_map`에 들어있는 정확한 원문 문자열(Nooch1_대사.txt / Nooch2_대사.txt)을
    #    선형 스캔으로 정확 매칭하면(가장 긴 매치 우선, 커서 전진), 명령어 내부를 건드릴 확률이 0%!

    # 빠른 매칭을 위해 sec_map + global_map에서 decoded_str에 실제로 등장하는 키만 필터링
    candidates = {}
    for k, v in sec_map.items():
        if k and k in decoded_str:
            candidates[k] = v
    for k, v in global_map.items():
        if k and k not in candidates and k in decoded_str:
            candidates[k] = v
    # 독립 줄(메뉴 항목 등)로 등장하는 1글자 한자 폴백 보강
    for k, v in SINGLE_KANJI_FALLBACK.items():
        if k not in candidates:
            if f"\r\n{k}\r\n" in decoded_str:
                candidates[f"\r\n{k}\r\n"] = f"\r\n{v}\r\n"
            if f"\n{k}\n" in decoded_str:
                candidates[f"\n{k}\n"] = f"\n{v}\n"

    if not candidates:
        return _encode_cmd_segment(decoded_str, esc4_mode=esc4_mode), 0, 0

    # 첫 글자 기준 인덱스 -> 긴 키 우선 정렬 (O(N) 고속 스캔)
    by_first: dict[str, list[tuple[str, str]]] = {}
    for k, v in candidates.items():
        by_first.setdefault(k[0], []).append((k, v))
    for ch in by_first:
        by_first[ch].sort(key=lambda kv: -len(kv[0]))

    out = bytearray()
    i = 0
    n = len(decoded_str)
    patched = 0
    in_cmd_buf = []

    def flush_cmd():
        if in_cmd_buf:
            out.extend(_encode_cmd_segment("".join(in_cmd_buf), esc4_mode=esc4_mode))
            in_cmd_buf.clear()

    while i < n:
        ch = decoded_str[i]
        # \x04XX 제어 시퀀스는 무조건 그대로 통과
        if esc4_mode and ch == "\x04" and i + 2 < n:
            in_cmd_buf.append(decoded_str[i : i + 3])
            i += 3
            continue

        matched = False
        cands = by_first.get(ch)
        if cands:
            for jp, kr in cands:
                if decoded_str.startswith(jp, i):
                    flush_cmd()
                    # 변수 플레이스홀더 정규화 (Nooch 2에서 ★★로 번역됐어도 ＊ 토큰으로 변환)
                    kr_norm = kr
                    if var_placeholder == "＊" and "★★" in kr_norm:
                        kr_norm = kr_norm.replace("★★", "＊")
                    elif var_placeholder == "★★" and "＊" in kr_norm and "＊" not in jp:
                        kr_norm = kr_norm.replace("＊", "★★")
                    # 연속된 1글자 메뉴 항목("\nX\n" / "\r\nX\r\n")은 뒤쪽 개행을 소비하지 않아야 다음 줄도 매칭됨
                    if len(jp) >= 5 and jp.startswith("\r\n") and jp.endswith("\r\n") and kr_norm.startswith("\r\n") and kr_norm.endswith("\r\n"):
                        out.extend(
                            pc98_korean.encode_pc98_korean(
                                kr_norm[:-2],
                                var_token=var_token,
                                var_placeholder=var_placeholder,
                                keep_ascii=False,
                            )
                        )
                        i += len(jp) - 2
                    elif len(jp) >= 3 and jp.startswith("\n") and jp.endswith("\n") and kr_norm.startswith("\n") and kr_norm.endswith("\n"):
                        out.extend(
                            pc98_korean.encode_pc98_korean(
                                kr_norm[:-1],
                                var_token=var_token,
                                var_placeholder=var_placeholder,
                                keep_ascii=False,
                            )
                        )
                        i += len(jp) - 1
                    elif len(jp) >= 3 and jp.startswith("{") and jp.endswith("}") and kr_norm.startswith("{") and kr_norm.endswith("}"):
                        # Nooch 2 조건 블록 내 {山} 등 ASCII 중괄호 제어문자 원형 보존
                        out.extend(
                            b"{"
                            + pc98_korean.encode_pc98_korean(
                                kr_norm[1:-1],
                                var_token=var_token,
                                var_placeholder=var_placeholder,
                                keep_ascii=False,
                            )
                            + b"}"
                        )
                        i += len(jp)
                    else:
                        out.extend(
                            pc98_korean.encode_pc98_korean(
                                kr_norm,
                                var_token=var_token,
                                var_placeholder=var_placeholder,
                                keep_ascii=False,
                            )
                        )
                        i += len(jp)
                    patched += 1
                    matched = True
                    break
        if not matched:
            # 원문 미번역 텍스트 안의 주인공 변수 플레이스홀더 복원
            if var_placeholder and decoded_str.startswith(var_placeholder, i):
                flush_cmd()
                out.extend(var_token)
                i += len(var_placeholder)
            else:
                in_cmd_buf.append(ch)
                i += 1

    flush_cmd()
    return bytes(out), patched, len(candidates)


# ---------------------------------------------------------------------------
# NOOCH 1 EXE 시스템/메뉴 문자열 인플레이스 한글 패치 (길이/오프셋 100% 보존)
# ---------------------------------------------------------------------------
NOOCH1_EXE_PATCHES: list[tuple[int, int, str]] = [
    # (파일 오프셋, 원본 바이트 길이, 한국어 번역 — ASCII 명령어 `(C0)` 등 그대로 유지)
    (0x135F0, 16, "(C0)한 번 더"),
    (0x13601, 12, "그만할래"),
    (0x1360E, 6, "１번"),
    (0x13615, 6, "２번"),
    (0x1361C, 6, "３번"),
    (0x13623, 6, "４번"),
    (0x1362A, 6, "５번"),
    (0x13631, 24, "또 놀러 와. 잘 자."),
    (0x13663, 14, "이어서 하기"),
    (0x13672, 14, "처음부터 시작"),
    (0x13681, 14, "이름 변경"),
    (0x13690, 8, "시작하기"),
    (0x13699, 12, "역시 그만"),
    (
        0x136B0,
        252,
        '「누크」의 세계에 오신 걸 환영합니다！(A0042C6a0043)처음 시작은 「처음부터 시작」을，(D)이어하기는 「이어서 하기」를 선택하세요．(D)주인공 이름 변경은 「이름 변경」을 선택하세요．(A0042C0a0043)',
    ),
    (0x137AD, 41, "(T1자， 여기까지예요～～～！*Rt2*)"),
    (0x13844, 18, "메모리 부족"),
    (0x13857, 30, "힙 메모리가 손상됨"),
    (0x13A20, 18, "문자 크기 오류"),
    (0x13AE7, 16, "방송국이 보인다"),
    (0x13AF8, 20, "러브호텔이 보인다"),
    (0x13B0D, 16, "점집이 보인다"),
    (0x13B1E, 16, "백화점이 보인다"),
    (0x13B2F, 14, "도서관 보인다"),
    (0x13B3E, 24, "도서관 옆이 찻집이다"),
    (0x13B61, 23, "(C0)공원에 도착했다(R)"),
    (0x13B79, 8, "［보기］"),
    (0x13B82, 8, "왼쪽으로"),
    (0x13B8B, 8, "오른쪽"),
    (0x13BA3, 4, "가기"),
    (0x13DD8, 6, "지하牢" if False else "지하옥"),
    (0x13DE4, 6, "경비실"),
    (0x13DEB, 6, "화학실"),
    (0x13DF2, 6, "휴게실"),
    (0x13DF9, 6, "연구실"),
    (0x13E00, 8, "사원식당"),
    (0x13E09, 6, "사장실"),
    (0x13E10, 17, "%s에 도착했어(R)"),
    (0x13EB9, 45, "【피릴】「싫다고 말했잖아！」(R)"),
    (0x13EF1, 43, "【피릴】「믿을 수 없어…！」(R)"),
    (0x13F21, 74, "【피릴】「(C2)꺄아아아아아아아아아아악！(C0)」"),
    (0x13F6C, 74, "【피릴】「(C6)그만해애애애애애애애애！(C0)」"),
    (0x13FB7, 22, "【피릴】「흥！」"),
    (
        0x13FCE,
        165,
        "(L004a0044)이것으로 제１장은 끝입니다．(A0042a0043)어땠어？ 어려웠니？(A0042a0043)자， 이제부터 제２장이야． 아직 갈 길이 머니까 힘내！(A0042C0a0043MF)",
    ),
    (
        0x14074,
        247,
        "(L004a0044)수고했어． 제２장은 여기까지야．(A0042a0043)마지막 난관도 잘 넘겼네．(A0042a0043)앞으로 제３장， 제４장이 이어지니까 계속 힘내야 해！(A0042C0a0043MF)그럼 계속해서 제３장을 즐겨주세요．(A0042C0a0043MF)",
    ),
    (
        0x1416C,
        255,
        "(L004a0044)제３장은 여기까지입니다．(A0042a0043)제３장은 좀 야했죠？(T꽤 야한 전개였잖아！*A0042a0043)레미 일행에게 조종당하는 모모이 준이 등장하며 이야기는……(A0042a0043T*)자， 제４장도 힘내！(A0042C0a0043MF)",
    ),
    (
        0x1426C,
        367,
        "(L004a0044)사장을 만난 건 좋았는데 붙잡혀 버린 우리！(A0042a0043)겨우 도망치긴 했는데 앞으로 어쩌지？(A0042a0043)드디어 이야기도 클라이맥스입니다．(A0042a0043)절체절명의 대위기！！(A0042a0043)과연 음모를 막아낼 수 있을까요？(A0042a0043)당신의 실력에 달렸어요． 자， 최종장 힘내봐요！(A0042C0a0043MF)",
    ),
    (0x1579A, 8, "시스템"),
    (0x157BA, 6, "세이브"),
    (0x157C1, 6, "로드"),
    (0x157C8, 8, "표시속도"),
    (0x157D1, 10, "마우스속도"),
    (0x157DC, 4, "종료"),
    (0x157E1, 6, "１번"),
    (0x157E8, 6, "２번"),
    (0x157EF, 6, "３번"),
    (0x157F6, 6, "４번"),
    (0x157FD, 6, "５번"),
    (0x15804, 12, "역시 그만"),
    (0x15811, 4, "빠름"),
    (0x15816, 4, "보통"),
    (0x1581B, 4, "느림"),
    (0x15820, 16, "그대로 두기"),
    (0x15831, 50, "으음， 궁금하니까 조금만 더 해볼까"),
    (0x15864, 48, "궁금하지만 졸리니 자야지… 세이브했나？"),
    (0x15898, 46, "(MF)누크를 종료합니다． 안녕히 주무세요．"),
]


def _encode_exe_ui_string(text: str) -> bytes:
    """EXE 내장 문자열용 인코더: ASCII 제어명령 `(A0042...)`, `%s`, `(R)`, `(MF)` 등은 유지하고 한국어만 PC-98 Shift-JIS로 변환"""
    out = bytearray()
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        # `( ... )` 스크립트 명령어 구간 보존
        if ch == "(":
            end = text.find(")", i + 1)
            if end > i and all(ord(c) < 0x80 for c in text[i : end + 1]):
                out += text[i : end + 1].encode("ascii")
                i = end + 1
                continue
            # `(T...*...)` 내부는 한글 포함 가능: `(T` / `(T1` 만 ASCII, `*...*)` 만 ASCII
            if text.startswith("(T1", i):
                out += b"(T1"
                i += 3
                continue
            if text.startswith("(T", i):
                out += b"(T"
                i += 2
                continue
        if ch == "*":
            end = text.find(")", i + 1)
            if end > i and all(ord(c) < 0x80 for c in text[i : end + 1]):
                out += text[i : end + 1].encode("ascii")
                i = end + 1
                continue
        if text.startswith("%s", i):
            out += b"%s"
            i += 2
            continue
        out += pc98_korean.encode_char_pc98(ch, keep_ascii=False)
        i += 1
    return bytes(out)


def patch_nooch1_exe(exe_data: bytes) -> bytes:
    buf = bytearray(exe_data)
    patched = 0
    for off, orig_len, kr_text in NOOCH1_EXE_PATCHES:
        enc = _encode_exe_ui_string(kr_text)
        if len(enc) > orig_len:
            # 2바이트 한글 절단 방지 안전 트림
            trimmed = bytearray()
            j = 0
            while j < len(enc):
                step = 2 if (0x81 <= enc[j] <= 0x9F or 0xE0 <= enc[j] <= 0xEF) else 1
                if len(trimmed) + step <= orig_len:
                    trimmed += enc[j : j + step]
                    j += step
                else:
                    break
            enc = bytes(trimmed)
        # 남은 공간은 NUL(0x00)로 패딩 (C 문자열 종료 보장)
        padded = enc + b"\x00" * (orig_len - len(enc))
        buf[off : off + orig_len] = padded
        patched += 1
    print(f"  NOOCH.EXE 시스템/시작 메뉴 문자열 {patched}곳 한글 패치 완료")
    return _patch_exe_extra_table(bytes(buf), nooch_extra_translations.NOOCH1_EXTRA_EXE_PATCHES, "NOOCH.EXE(추가)")


def _patch_exe_extra_table(exe_data: bytes, table: list[tuple[int, int, str]], label: str) -> bytes:
    """포맷 지정자(%lu/%d/%s), ESC 시퀀스(\x1b), ASCII 기호를 보존하면서 잔여 일본어 문자열 패치."""
    buf = bytearray(exe_data)
    for off, orig_len, kr_text in table:
        enc = pc98_korean.encode_pc98_korean(kr_text, keep_ascii=True)
        if len(enc) > orig_len:
            trimmed = bytearray()
            j = 0
            while j < len(enc):
                step = 2 if (0x81 <= enc[j] <= 0x9F or 0xE0 <= enc[j] <= 0xEF) else 1
                if len(trimmed) + step <= orig_len:
                    trimmed += enc[j : j + step]
                    j += step
                else:
                    break
            enc = bytes(trimmed)
        buf[off : off + orig_len] = enc + b"\x00" * (orig_len - len(enc))
    if table:
        print(f"  {label} 잔여 시스템/에러 문자열 {len(table)}곳 한글 패치 완료")
    return bytes(buf)


# ---------------------------------------------------------------------------
# NOOCH 1 패처
# ---------------------------------------------------------------------------
def patch_nooch1(
    orig_hdi: Path,
    src_txt: Path,
    kr_txt: Path | None,
    glossary_path: Path | None,
    out_hdi: Path,
) -> dict:
    print("\n=== [Nooch 1] 한글패치 빌드 시작 ===")
    glossary = load_glossary(glossary_path)
    sec_maps, global_map = load_translation_maps(src_txt, kr_txt, glossary)
    _, items = read_hdi_all_files(orig_hdi)
    file_map = {x["path"].upper(): x["data"] for x in items if x["kind"] == "F"}

    # TEXT.MAP 로드
    tm_data = file_map["NOOCH\\TEXT.MAP"]
    words1 = tm_data[2:].split(b"\n")

    replacements: dict[str, bytes] = {}
    if "NOOCH\\NOOCH.EXE" in file_map:
        exe1 = patch_nooch1_exe(file_map["NOOCH\\NOOCH.EXE"])
        exe1 = hangul_name_patch.patch_nooch1_hangul_name(exe1)
        exe1 = gaiji_font_patch.patch_nooch1_gaiji(exe1)
        print("  NOOCH.EXE 조합식 한글 이름 입력기 + 폰트리스 GAIJI 한글 엔진 패치 완료")
        replacements["NOOCH\\NOOCH.EXE"] = exe1
    # 기본 주인공 이름(梅千代) -> 우메치요 교체 (TEXT.MAP / TEXT.ORG)
    if "NOOCH\\TEXT.MAP" in file_map:
        replacements["NOOCH\\TEXT.MAP"] = _patch_n1_text_map_default_name(file_map["NOOCH\\TEXT.MAP"])
    if "NOOCH\\TEXT.ORG" in file_map:
        replacements["NOOCH\\TEXT.ORG"] = _patch_n1_text_map_default_name(file_map["NOOCH\\TEXT.ORG"])
    replacements["NOOCH\\KRFONT16.DAT"] = _load_krfont16_bytes()
    extra_n1 = nooch_extra_translations.get_extra_hdi_files(1)
    replacements.update(extra_n1)
    print(f"  Nooch 1 기본 주인공 이름 -> '{DEFAULT_PROTAG_KR}', KRFONT16.DAT & 스태프롤/매뉴얼 {len(extra_n1)}개 한글화 탑재")
    total_patched = 0
    max_body = 0

    seen_keys = sorted(k for k in file_map if k.startswith("NOOCH\\SEEN") and k.endswith(".TXT"))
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
                if v == 1:
                    parts.append("★★")
                else:
                    parts.append(words1[v - 1].decode("cp932", errors="replace"))
            else:
                parts.append(f"\x04{v:02x}")
        decoded_str = "".join(parts)

        new_body, patched, _ = _split_and_patch_text_stream(
            decoded_str,
            sec_maps.get(fname, {}),
            global_map,
            var_placeholder="★★",
            var_token=b"\x01\x01",
            esc4_mode=True,
        )
        if has_nul:
            new_body += b"\x00"
        if len(new_body) > 62000:
            raise RuntimeError(f"Nooch 1 {fname} 크기 초과 위험: {len(new_body)}B")
        max_body = max(max_body, len(new_body))
        replacements[key] = hdr + new_body
        total_patched += patched

    print(f"  Nooch 1 SEEN 파일 {len(seen_keys)}개 처리 | 총 {total_patched:,}개 대사 패치 | 최대 본문 크기 {max_body:,}B (<65,535B)")
    rebuild_hdi_with_replacements(orig_hdi, replacements, out_hdi, "NOOCH1_KR")
    return {"files": len(seen_keys), "patched": total_patched, "max_body": max_body}


# ---------------------------------------------------------------------------
# NOOCH 2 / NOOCH 3 EXE 시스템·시작 메뉴 인플레이스 한글 패치 (길이/오프셋 100% 보존)
# ---------------------------------------------------------------------------
NOOCH2_EXE_PATCHES: list[tuple[int, int, str]] = [
    (0x224AC, 14, "이어서 하기"),
    (0x224BB, 14, "처음부터 시작"),
    (0x224CA, 14, "이름 변경"),
    (0x224D9, 14, "역시 그만두기"),
    (0x224E8, 8, "시작하기"),
    (0x224F1, 12, "역시 그만"),
    (0x224FE, 12, "소녀 보기"),
    (0x22519, 10, "그만두기"),
    (0x24200, 14, "메모리 손상！"),
    (0x2421B, 8, "시스템"),
    (0x24227, 10, "구조 오류"),
    (0x2425B, 6, "세이브"),
    (0x24262, 6, "로드"),
    (0x24272, 10, "마우스속도"),
    (0x2427D, 12, "음원 스위치"),
    (0x2428A, 12, "디스플레이"),
    (0x24297, 6, "테두리"),
    (0x2429E, 4, "종료"),
    (0x242A3, 4, "빠름"),
    (0x242A8, 4, "보통"),
    (0x242AD, 4, "느림"),
    (0x242B2, 16, "그대로 두기"),
    (0x242C3, 50, "으음， 궁금하니까 조금만 더 해볼까"),
    (0x242F6, 50, "궁금하지만 졸리니 자야지！ 세이브했나？"),
    (0x24329, 10, "소리 켜기"),
    (0x24334, 8, "소리끄기"),
    (0x2433D, 14, "컬러 모니터"),
    (0x2434C, 12, "액정 모니터"),
    (0x24359, 12, "게임테두리１"),
    (0x24366, 12, "게임테두리２"),
    (0x24373, 12, "게임테두리３"),
    (0x24380, 12, "게임테두리４"),
    (0x2438D, 12, "게임테두리５"),
    (0x243A8, 10, "역시 그만"),
    (0x243B6, 44, "(MF)게임을 종료합니다． 안녕히 주무세요．"),
    (0x24664, 18, "문자 크기 오류"),
    (0x2482F, 13, "모니터 선택"),
    (0x2483D, 14, "아날로그ＣＲＴ"),
    (0x2484C, 14, "　액정８단계　"),
    (0x2485B, 80, "【하늘의 목소리】「하드웨어에 이상이 있나 봐요… 리셋해 주세요．」"),
    (0x248AC, 80, "【하늘의 목소리】「드라이브１ 플로피의 쓰기 방지를 해제해 주세요．」"),
    (0x248FD, 58, "【하늘의 목소리】「드라이브에 디스크를 넣어주세요！！」"),
    (0x24938, 44, "【하늘의 목소리】「디스크가 달라요～！！」"),
    (0x24CCC, 22, "이름을 입력해 주세요"),
    (0x250C2, 4, "노랑"),
    (0x250C7, 4, "파랑"),
    (0x250CC, 6, "분홍"),
    (0x250D3, 6, "회색"),
    (0x250DA, 8, "주황색"),
    (0x250E3, 4, "초록"),
    (0x250E8, 4, "갈색"),
    (0x250ED, 6, "암갈색"),
    (0x253A1, 48, "답이 틀렸습니다．(D)다시 입력해 주세요．(R)"),
    (0x253D2, 55, "３번 틀렸습니다．(D)리셋하고 다시 시작하세요．(MF)"),
]

NOOCH3_EXE_PATCHES: list[tuple[int, int, str]] = [
    (0x17C53, 20, "수고하셨습니다．"),
    (0x17C68, 42, "디스크를 뺀 뒤 전원을 꺼 주세요．"),
    (0x17DF0, 18, "문자 크기 오류"),
    (0x17F2F, 34, "하드웨어에 이상이 감지되었습니다"),
    (0x17F52, 24, "　　　리셋해 주세요"),
    (0x17FE3, 28, "　　　디스크가 다릅니다！！"),
    (0x18000, 32, "　디스크 빈 공간이 부족합니다"),
    (0x18021, 24, "　　세이브를 중단합니다"),
    (0x18047, 4, "전문"),
    (0x1804E, 4, "선택"),
    (0x18342, 2, "제"),
    (0x18346, 2, "장"),
    (0x183DC, 42, "☆☆☆☆☆☆☆　이전 페이지　☆☆☆☆☆☆"),
    (0x18407, 42, "☆☆☆☆☆☆☆　다음 페이지　☆☆☆☆☆☆"),
    (0x18440, 14, "메시지 속도"),
    (0x18461, 14, "메뉴로 복귀"),
    (0x18470, 8, "▲　빠름"),
    (0x18480, 4, "보통"),
    (0x18485, 8, "▼　느림"),
    (0x1848E, 14, "계속 진행하기"),
    (0x1849D, 14, "아날로그１６색"),
    (0x184AC, 14, "디지털８단계"),
    (0x184BB, 12, "모니터 선택"),
    (0x184C8, 14, "　처음부터　"),
    (0x184D7, 14, "　　로드　　"),
    (0x184E6, 14, "　이름 입력　"),
    (0x184F5, 14, "　게임 종료　"),
    (0x18504, 14, "정말 종료하기"),
    (0x18513, 12, "게임 선택"),
    (0x18520, 12, "데이터 선택"),
    (0x1874A, 8, "이동속도"),
    (0x18765, 12, "창 배경"),
    (0x18772, 14, "메뉴로 복귀"),
    (0x18781, 8, "▲　빠름"),
    (0x18793, 4, "보통"),
    (0x18798, 8, "▼　느림"),
    (0x187A1, 14, "계속 진행하기"),
    (0x187B0, 14, "５０％　메쉬"),
    (0x187BF, 14, "１００％　검정"),
]


def _patch_exe_table(exe_data: bytes, table: list[tuple[int, int, str]], label: str) -> bytes:
    buf = bytearray(exe_data)
    for off, orig_len, kr_text in table:
        enc = _encode_exe_ui_string(kr_text)
        if len(enc) > orig_len:
            trimmed = bytearray()
            j = 0
            while j < len(enc):
                step = 2 if (0x81 <= enc[j] <= 0x9F or 0xE0 <= enc[j] <= 0xEF) else 1
                if len(trimmed) + step <= orig_len:
                    trimmed += enc[j : j + step]
                    j += step
                else:
                    break
            enc = bytes(trimmed)
        buf[off : off + orig_len] = enc + b"\x00" * (orig_len - len(enc))
    print(f"  {label} 시스템/시작 메뉴 문자열 {len(table)}곳 한글 패치 완료")
    return bytes(buf)


# ---------------------------------------------------------------------------
# NOOCH 2 패처
# ---------------------------------------------------------------------------
def decode_n2_body(data: bytes, words2: list[bytes]) -> str:
    """Nooch 2 SEEN*.TXT (I0 이후) 디코딩 (0x81 0x96 -> '＊', 0x04 nn -> \x04XX 보존)"""
    parts: list[str] = []
    buf = bytearray()

    def flush():
        if buf:
            parts.append(buf.decode("cp932", errors="replace"))
            buf.clear()

    i, n = 0, len(data)
    while i < n:
        b = data[i]
        if b == 0:
            break
        if b == 0x81 and i + 1 < n and data[i + 1] == 0x96:
            buf += "＊".encode("cp932")
            i += 2
        elif b == 0x01:
            idx = 0xFF - data[i + 1]
            if 0 <= idx < len(words2):
                buf += words2[idx]
            i += 2
        elif b == 0x04:
            flush()
            parts.append(f"\x04{data[i + 1]:02x}")
            i += 2
        elif b > 0xDF or (0x81 <= b <= 0x9F):
            buf += data[i : i + 2]
            i += 2
        elif b > 0x9F:
            buf += n1_codec.HALF2HIRA.get(b, bytes([b]))
            i += 1
        elif b < 0x80:
            buf.append(b)
            i += 1
        else:  # 0x80 bit-pack
            w = data[i + 1] | (data[i + 2] << 8)
            i += 3
            for sh in range(14, -1, -2):
                c = (w >> sh) & 3
                if c == 0:
                    break
                nb = data[i]
                i += 1
                if nb == 0x96:
                    buf += "＊".encode("cp932")
                else:
                    buf.append(0x80 + c)
                    buf.append(nb)
    flush()
    return "".join(parts)


def patch_nooch2(
    orig_hdi: Path,
    src_txt: Path,
    kr_txt: Path | None,
    glossary_path: Path | None,
    out_hdi: Path,
) -> dict:
    print("\n=== [Nooch 2] 한글패치 빌드 시작 ===")
    glossary = load_glossary(glossary_path)
    sec_maps, global_map = load_translation_maps(src_txt, kr_txt, glossary)
    _, items = read_hdi_all_files(orig_hdi)
    file_map = {x["path"].upper(): x["data"] for x in items if x["kind"] == "F"}

    mac_raw = file_map["NOOCH2\\SYSTEM.MAC"]
    m_start = mac_raw.find(b"#MAP={")
    m_end = mac_raw.find(b"};", m_start)
    words2 = mac_raw[m_start:m_end].split(b"\r\n")[1:]
    if words2 and words2[-1] == b"":
        words2 = words2[:-1]

    replacements: dict[str, bytes] = {}
    if "NOOCH2\\NOOCH2.EXE" in file_map:
        exe2 = _patch_exe_table(file_map["NOOCH2\\NOOCH2.EXE"], NOOCH2_EXE_PATCHES, "NOOCH2.EXE")
        exe2 = _patch_exe_extra_table(exe2, nooch_extra_translations.NOOCH2_EXTRA_EXE_PATCHES, "NOOCH2.EXE(추가)")
        exe2 = hangul_name_patch.patch_nooch2_hangul_name(exe2)
        exe2 = gaiji_font_patch.patch_nooch2_gaiji(exe2)
        print("  NOOCH2.EXE 조합식 한글 이름 입력기 + 폰트리스 GAIJI 한글 엔진 패치 완료")
        replacements["NOOCH2\\NOOCH2.EXE"] = exe2
    # 기본 주인공 이름(梅千代) -> 우메치요 교체 (NAME.DAT)
    replacements["NOOCH2\\NAME.DAT"] = pc98_korean.encode_pc98_korean(DEFAULT_PROTAG_KR)
    krfont16_bytes = _load_krfont16_bytes()
    replacements["NOOCH2\\KRFONT16.DAT"] = krfont16_bytes
    # 우측 성격 파라미터 사이드바(NOOCH2A~D.PDT) 한글 이미지 패치
    sidebar_pdts = n2_sidebar_patch.patch_all_nooch2_sidebars(file_map, krfont16_bytes, pref="NOOCH2\\")
    replacements.update(sidebar_pdts)
    print(f"  Nooch 2 기본 주인공 이름 -> '{DEFAULT_PROTAG_KR}', KRFONT16.DAT(76,832B), 한글 사이드바 PDT {len(sidebar_pdts)}개 패치 완료")
    total_patched = 0
    max_body = 0

    seen_keys = sorted(
        k for k in file_map
        if k.startswith("NOOCH2\\SEEN") and k.endswith(".TXT") and "\\ORIG\\" not in k
    )
    for key in seen_keys:
        fname = key.split("\\")[-1]
        raw = file_map[key]
        i0 = raw.find(b"I0")
        if i0 < 0:
            continue
        hdr = raw[:i0]
        body_raw = raw[i0:]
        has_nul = body_raw.endswith(b"\x00")
        if fname == "SEEN200.TXT":
            # SEEN200.TXT는 전반부/끝부분에 NEC 반각 CGROM 스태프롤(0x85xx/0x8640)이 있으므로
            # (MLPURURU.OOO1*) ~ To Be Continued(\x85\x73) 사이의 에필로그 대사 구간만 정밀 패치
            m_epi = body_raw.find(b"(MLPURURU.OOO1*)")
            m_end = body_raw.find(b"\x85\x73(w010)", m_epi if m_epi >= 0 else 0)
            if m_epi >= 0 and m_end > m_epi:
                epi_start = m_epi + len(b"(MLPURURU.OOO1*)")
                epi_str = decode_n2_body(body_raw[epi_start:m_end], words2)
                epi_patched, patched, _ = _split_and_patch_text_stream(
                    epi_str,
                    sec_maps.get(fname, {}),
                    global_map,
                    var_placeholder="＊",
                    var_token=b"\x81\x96",
                    esc4_mode=True,
                )
                new_body = body_raw[:epi_start] + epi_patched + body_raw[m_end:]
                if len(new_body) > 62000:
                    raise RuntimeError(f"Nooch 2 {fname} 크기 초과 위험: {len(new_body)}B")
                max_body = max(max_body, len(new_body))
                replacements[key] = hdr + new_body
                total_patched += patched
            continue
        decoded_str = decode_n2_body(body_raw, words2)

        new_body, patched, _ = _split_and_patch_text_stream(
            decoded_str,
            sec_maps.get(fname, {}),
            global_map,
            var_placeholder="＊",
            var_token=b"\x81\x96",
            esc4_mode=True,
        )
        if has_nul:
            new_body += b"\x00"
        if len(new_body) > 62000:
            raise RuntimeError(f"Nooch 2 {fname} 크기 초과 위험: {len(new_body)}B")
        max_body = max(max_body, len(new_body))
        replacements[key] = hdr + new_body
        total_patched += patched

    print(f"  Nooch 2 SEEN 파일 {len(seen_keys)}개 처리 | 총 {total_patched:,}개 대사 패치 | 최대 본문 크기 {max_body:,}B (<65,535B)")
    rebuild_hdi_with_replacements(orig_hdi, replacements, out_hdi, "NOOCH2_KR")
    return {"files": len(seen_keys), "patched": total_patched, "max_body": max_body}


# ---------------------------------------------------------------------------
# NOOCH 3 패처 (Okumura LZSS + 116/116 결정론적 블록 재빌드)
# ---------------------------------------------------------------------------
def lzss_decompress(src: bytes, out_len: int) -> bytes:
    ring = bytearray(4096)
    r = 0xFEE
    out = bytearray()
    i = 0
    flags = 0
    n = len(src)
    while len(out) < out_len and i < n:
        flags >>= 1
        if (flags & 0x100) == 0:
            flags = src[i] | 0xFF00
            i += 1
        if flags & 1:
            c = src[i]
            i += 1
            out.append(c)
            ring[r] = c
            r = (r + 1) & 0xFFF
        else:
            b1 = src[i]
            b2 = src[i + 1]
            i += 2
            pos = b1 | ((b2 & 0xF0) << 4)
            length = (b2 & 0x0F) + 3
            for k in range(length):
                c = ring[(pos + k) & 0xFFF]
                out.append(c)
                ring[r] = c
                r = (r + 1) & 0xFFF
                if len(out) >= out_len:
                    break
    return bytes(out)


def lzss_compress(raw: bytes) -> bytes:
    """NK3.EXE (0x713E) 호환 고속 Okumura LZSS 압축기 (ring=4096, init=0x00, r=0xFEE, min=3, max=18)"""
    n = len(raw)
    ring = bytearray(4096)
    r = 0xFEE
    out = bytearray()
    # 해시 테이블(3바이트 -> 최근 링버퍼 위치 리스트)로 초고속 매칭
    table: dict[bytes, list[int]] = {}

    def insert_pos(pos_ring: int, pos_raw: int):
        if pos_raw + 3 <= n:
            key = raw[pos_raw : pos_raw + 3]
            lst = table.get(key)
            if lst is None:
                table[key] = [pos_ring]
            else:
                lst.append(pos_ring)
                if len(lst) > 16:
                    del lst[:-16]

    i = 0
    # 시작 직전 0x00 반복 매칭도 활용할 수 있도록 링의 0x00 영역 1개 등록
    table[b"\x00\x00\x00"] = [0]

    while i < n:
        flag_pos = len(out)
        out.append(0)
        flags = 0
        for bit in range(8):
            if i >= n:
                break
            best_len = 0
            best_pos = 0
            if i + 3 <= n:
                key = raw[i : i + 3]
                cands = table.get(key)
                if cands:
                    max_m = min(18, n - i)
                    for cand_p in reversed(cands):
                        # 자기 자신 덮어쓰기 방지 (r == cand_p 제외)
                        if cand_p == r:
                            continue
                        mlen = 0
                        while mlen < max_m:
                            # 링 버퍼 현재 상태 기준 비교 (중첩 복사는 피하고 안전 매칭)
                            rp = (cand_p + mlen) & 0xFFF
                            if rp == r:
                                break
                            if ring[rp] == raw[i + mlen]:
                                mlen += 1
                            else:
                                break
                        if mlen > best_len:
                            best_len = mlen
                            best_pos = cand_p
                            if best_len == max_m:
                                break

            if best_len >= 3:
                # bit=0 -> match
                b1 = best_pos & 0xFF
                b2 = ((best_pos >> 4) & 0xF0) | (best_len - 3)
                out.append(b1)
                out.append(b2)
                for k in range(best_len):
                    insert_pos(r, i + k)
                    ring[r] = raw[i + k]
                    r = (r + 1) & 0xFFF
                i += best_len
            else:
                # bit=1 -> literal
                flags |= 1 << bit
                c = raw[i]
                out.append(c)
                insert_pos(r, i)
                ring[r] = c
                r = (r + 1) & 0xFFF
                i += 1
        out[flag_pos] = flags

    return bytes(out)


def decode_n3_text(data: bytes, tm_words: list[bytes]) -> str:
    out = bytearray()
    i, n = 0, len(data)
    while i < n:
        b = data[i]
        if b == 0:
            break
        if b == 0x7F:
            c = data[i + 1]
            i += 2
            for _ in range(c):
                out.append(0x83)
                out.append(data[i])
                i += 1
        elif 0xA0 <= b <= 0xDF:
            out += n1_codec.HALF2HIRA.get(b, bytes([b]))
            i += 1
        elif b == 0x7C:
            out += "★★".encode("cp932")
            i += 1
        elif b == 0x7D:
            out += "【★★】".encode("cp932")
            i += 1
        elif b == 0x7E:
            idx = 0xFF - data[i + 1]
            if 0 <= idx < len(tm_words):
                out += tm_words[idx]
            i += 2
        elif (0x81 <= b <= 0x9F) or (0xE0 <= b <= 0xFC):
            out += data[i : i + 2]
            i += 2
        else:
            out.append(b)
            i += 1
    return out.decode("cp932", errors="replace")


def encode_n3_korean(kr: str) -> bytes:
    """Nooch 3용 한국어 인코딩: 【★★】 -> 0x7D, ★★ -> 0x7C, 나머지 -> PC-98 한글 Shift-JIS"""
    if "【★★】" in kr:
        parts = kr.split("【★★】")
        return b"\x7d".join(encode_n3_korean(p) for p in parts)
    return pc98_korean.encode_pc98_korean(kr, var_token=b"\x7c", var_placeholder="★★", keep_ascii=False)


def _truncate_sjis(b: bytes, max_bytes: int) -> bytes:
    """Shift-JIS 2바이트 문자 중간이 잘리지 않도록 max_bytes 이내로 안전 절단."""
    if len(b) <= max_bytes:
        return b
    out = bytearray()
    i = 0
    n = len(b)
    while i < n:
        c = b[i]
        step = 2 if ((0x81 <= c <= 0x9F) or (0xE0 <= c <= 0xFC)) and i + 1 < n else 1
        if len(out) + step > max_bytes:
            break
        out += b[i : i + step]
        i += step
    return bytes(out)


def parse_n3_scene(raw: bytes) -> dict:
    # NK3.EXE 0x11ba6..0x11d21:
    #   raw[0:6]   = u16 len1, len2, len3 (특수 스크립트 블록 3개 길이; 보통 0,0,0 — 절대 덮어쓰면 안 됨!)
    #   raw[6:31]  = 25바이트 씬 제목 (0x6026 복사 후 0x6036=+16 위치에 강제 NUL 종료 -> 실효 최대 16B, 좌측 정렬)
    #   raw[31]    = 씬 플래그/챕터 바이트 (0x1937)
    #   raw[32..]  = n_verbs, verb_ids, ...
    prefix6 = raw[:6]
    title = raw[6:31]
    p = 32
    n_verbs = raw[p]
    p += 1
    p += 8  # verb_ids
    n_nouns_total = 0
    for _ in range(n_verbs):
        n_nouns_total += raw[p]
        p += 9
    n_event_blocks = 0
    for _ in range(n_nouns_total):
        g_cnt = raw[p]
        p += 1
        n_event_blocks += g_cnt
        for _ in range(g_cnt):
            sub_cnt = raw[p]
            p += 1
            p += sub_cnt * 3
    n_intro = raw[p]
    p += 1
    header = raw[31:p]

    intros = []
    for _ in range(n_intro):
        blen = struct.unpack_from("<H", raw, p)[0]
        p += 2
        intros.append(raw[p : p + blen])
        p += blen

    n_menus = n_verbs + n_nouns_total
    menus = []
    for _ in range(n_menus):
        mlen = raw[p]
        p += 1
        menus.append(raw[p : p + mlen])
        p += mlen

    events = []
    for _ in range(n_event_blocks):
        blen = struct.unpack_from("<H", raw, p)[0]
        p += 2
        events.append(raw[p : p + blen])
        p += blen

    assert p == len(raw), f"N3 parse mismatch: {p} != {len(raw)}"
    return {
        "prefix6": prefix6,
        "title": title,
        "header": header,
        "intros": intros,
        "menus": menus,
        "events": events,
    }


def rebuild_n3_scene(scene: dict) -> bytes:
    out = bytearray()
    out += scene["prefix6"]
    assert len(scene["prefix6"]) == 6 and len(scene["title"]) == 25
    out += scene["title"]
    out += scene["header"]
    for blk in scene["intros"]:
        out += struct.pack("<H", len(blk)) + blk
    for m in scene["menus"]:
        assert len(m) <= 255, f"N3 menu item too long: {len(m)}"
        out += bytes([len(m)]) + m
    for blk in scene["events"]:
        out += struct.pack("<H", len(blk)) + blk
    return bytes(out)


def patch_n3_block(
    blk: bytes,
    tm_words: list[bytes],
    sec_map: dict[str, str],
    global_map: dict[str, str],
) -> tuple[bytes, int]:
    """단일 Nooch 3 인트로/이벤트 블록 안의 모든 0xFF ( ... ) 대사 패치"""
    out = bytearray()
    i = 0
    n = len(blk)
    patched = 0
    while i < n:
        if blk[i] == 0xFF and i + 1 < n and blk[i + 1] == 0x28:
            # ')' 탐색 (Shift-JIS 2바이트 및 0x7E/0x7F 건너뛰기)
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
            jp = decode_n3_text(inner, tm_words)
            kr = (
                sec_map.get(jp)
                or global_map.get(jp)
                or SINGLE_KANJI_FALLBACK.get(jp)
                or SINGLE_KANJI_FALLBACK.get(jp.strip())
            )
            if kr is not None and kr != jp:
                out += b"\xff(" + encode_n3_korean(kr) + b")"
                patched += 1
            else:
                out += blk[i : j + 1]
            i = j + 1
        else:
            out.append(blk[i])
            i += 1
    return bytes(out), patched


def patch_nooch3(
    orig_hdi: Path,
    src_txt: Path,
    kr_txt: Path | None,
    glossary_path: Path | None,
    out_hdi: Path,
) -> dict:
    print("\n=== [Nooch 3] 한글패치 빌드 시작 ===")
    glossary = load_glossary(glossary_path)
    sec_maps, global_map = load_translation_maps(src_txt, kr_txt, glossary)
    _, items = read_hdi_all_files(orig_hdi)
    file_map = {x["path"].upper(): x["data"] for x in items if x["kind"] == "F"}

    tm_raw = file_map["NOOCH3\\B\\TEXTMAP.DAT"]
    tm_cnt, _ = struct.unpack_from("<HH", tm_raw, 0)
    tm_words = []
    p = 4
    for _ in range(tm_cnt):
        ln = tm_raw[p]
        p += 1
        tm_words.append(tm_raw[p : p + ln - 1])
        p += ln

    seen_a = file_map["NOOCH3\\A\\SEEN_A.TXT"]
    cnt = struct.unpack_from("<H", seen_a, 0)[0]
    ids = struct.unpack_from(f"<{cnt}H", seen_a, 2)
    offs = struct.unpack_from(f"<{cnt}I", seen_a, 2 + cnt * 2)
    base_off = 2 + cnt * 2 + cnt * 4

    new_segs: list[bytes] = []
    total_patched = 0
    max_raw_len = 0

    for sidx in range(cnt):
        o1 = base_off + offs[sidx]
        o2 = (base_off + offs[sidx + 1]) if sidx + 1 < cnt else len(seen_a)
        seg = seen_a[o1:o2]
        _, rl = struct.unpack_from("<HH", seg, 0)
        raw = lzss_decompress(seg[14:], rl)
        scene = parse_n3_scene(raw)

        sec_key = f"SEEN_A #{ids[sidx]:03d}"
        smap = sec_maps.get(sec_key, {})

        # 1) 씬 제목 (raw[6:31] 25바이트 좌측 정렬 + 우측 NUL 패딩; NK3.EXE 0x11cfd가 +16B에 강제 NUL 종료)
        t_jp = scene["title"].split(b"\x00")[0].decode("cp932", errors="replace")
        t_kr = smap.get(t_jp) or global_map.get(t_jp)
        if t_kr and t_kr != t_jp:
            t_enc = _truncate_sjis(encode_n3_korean(t_kr), 16)
            scene["title"] = t_enc + (b"\x00" * (25 - len(t_enc)))
            total_patched += 1

        # 2) 메뉴 항목
        new_menus = []
        for m_raw in scene["menus"]:
            if m_raw == b"\x7c":
                new_menus.append(m_raw)
                continue
            m_jp = decode_n3_text(m_raw, tm_words)
            m_kr = (
                smap.get(m_jp)
                or global_map.get(m_jp)
                or SINGLE_KANJI_FALLBACK.get(m_jp)
                or SINGLE_KANJI_FALLBACK.get(m_jp.strip())
            )
            if m_kr and m_kr != m_jp:
                m_enc = _truncate_sjis(encode_n3_korean(m_kr), 40)
                new_menus.append(m_enc)
                total_patched += 1
            else:
                new_menus.append(m_raw)
        scene["menus"] = new_menus

        # 3) 인트로 & 이벤트 블록
        new_intros = []
        for blk in scene["intros"]:
            nb, cnt_p = patch_n3_block(blk, tm_words, smap, global_map)
            new_intros.append(nb)
            total_patched += cnt_p
        scene["intros"] = new_intros

        new_events = []
        for blk in scene["events"]:
            nb, cnt_p = patch_n3_block(blk, tm_words, smap, global_map)
            new_events.append(nb)
            total_patched += cnt_p
        scene["events"] = new_events

        new_raw = rebuild_n3_scene(scene)
        assert new_raw[:6] == raw[:6], f"N3 prefix6 corrupted at scene #{ids[sidx]}"
        max_raw_len = max(max_raw_len, len(new_raw))
        comp = lzss_compress(new_raw)
        # 자가검증: 압축 해제 결과가 원본과 100% 바이트 일치하는지 즉시 검증!
        verify = lzss_decompress(comp, len(new_raw))
        assert verify == new_raw, f"LZSS round-trip mismatch at scene #{ids[sidx]}"

        # 14바이트 씬 헤더: u16 comp_total(10+len(comp)), u16 raw_len, ff 02, u32 comp_total-1, u32 raw_len
        comp_total = 10 + len(comp)
        new_seg = struct.pack("<HHBBII", comp_total, len(new_raw), 0xFF, 0x02, comp_total - 1, len(new_raw)) + comp
        new_segs.append(new_seg)

    # SEEN_A.TXT 재조립
    out_seen_a = bytearray()
    out_seen_a += struct.pack("<H", cnt)
    out_seen_a += struct.pack(f"<{cnt}H", *ids)
    cur_off = 0
    new_offs = []
    for seg in new_segs:
        new_offs.append(cur_off)
        cur_off += len(seg)
    out_seen_a += struct.pack(f"<{cnt}I", *new_offs)
    for seg in new_segs:
        out_seen_a += seg

    print(
        f"  Nooch 3 SEEN_A.TXT {cnt}개 씬 처리 (LZSS 자가검증 100% 통과) | "
        f"총 {total_patched:,}개 대사/메뉴 패치 | 크기 {len(seen_a):,}B -> {len(out_seen_a):,}B | 최대 씬 {max_raw_len:,}B"
    )
    n3_replacements = {
        "NOOCH3\\A\\SEEN_A.TXT": bytes(out_seen_a),
        "NOOCH3\\B\\NSEL.DAT": hangul_name_patch.build_nooch3_nsel_dat(),
        "NOOCH3\\A\\NAME.DAT": pc98_korean.encode_pc98_korean(DEFAULT_PROTAG_KR) + b"\r\n\x1a",
        "NOOCH3\\KRFONT16.DAT": _load_krfont16_bytes(),
    }
    extra_n3 = nooch_extra_translations.get_extra_hdi_files(3)
    n3_replacements.update(extra_n3)
    if "NOOCH3\\B\\NK3.EXE" in file_map:
        exe3 = _patch_exe_table(file_map["NOOCH3\\B\\NK3.EXE"], NOOCH3_EXE_PATCHES, "NK3.EXE")
        exe3 = _patch_exe_extra_table(exe3, nooch_extra_translations.NOOCH3_EXTRA_EXE_PATCHES, "NK3.EXE(추가)")
        exe3 = hangul_name_patch.patch_nooch3_hangul_name(exe3)
        exe3 = gaiji_font_patch.patch_nooch3_gaiji(exe3)
        print("  NK3.EXE + NSEL.DAT 조합식 한글 이름 입력기 + 폰트리스 GAIJI 한글 엔진 패치 완료")
        n3_replacements["NOOCH3\\B\\NK3.EXE"] = exe3
    print(f"  Nooch 3 기본 주인공 이름 -> '{DEFAULT_PROTAG_KR}', KRFONT16.DAT & 매뉴얼 {len(extra_n3)}개 한글화 탑재")
    rebuild_hdi_with_replacements(orig_hdi, n3_replacements, out_hdi, "NOOCH3_KR")
    return {"scenes": cnt, "patched": total_patched, "seen_a_bytes": len(out_seen_a)}


# ---------------------------------------------------------------------------
# 에뮬레이터 한글 폰트 및 사용법 패키징
# ---------------------------------------------------------------------------
def package_fonts_and_readme(out_dir: Path, sample_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    fonts_dir = out_dir / "fonts"
    fonts_dir.mkdir(exist_ok=True)

    # 샘플 폴더에서 PC-98 공용 한글 폰트 BMP 자동 복사
    extractions = [
        (sample_dir / "러스티 (한글패치)" / "한글패치" / "rusty-pc98-2026.08.20.zip", "_emulator-font/ThinDungGeunMo.bmp", out_dir / "anex86.bmp"),
        (sample_dir / "러스티 (한글패치)" / "한글패치" / "rusty-pc98-2026.08.20.zip", "_emulator-font/ThinDungGeunMo.bmp", fonts_dir / "anex86_둥근모(기본).bmp"),
        (sample_dir / "디자이어 - 배덕의 나선 (한글패치)" / "Desire_K_1.0.zip", "anex86폰트[굴림체].bmp", fonts_dir / "anex86_굴림체.bmp"),
        (sample_dir / "디자이어 - 배덕의 나선 (한글패치)" / "Desire_K_1.0.zip", "anex86폰트[돋움체].bmp", fonts_dir / "anex86_돋움체.bmp"),
        (sample_dir / "디자이어 - 배덕의 나선 (한글패치)" / "Desire_K_1.0.zip", "anex86폰트[신선명조체].bmp", fonts_dir / "anex86_신선명조체.bmp"),
        (sample_dir / "동급생 2 (한글패치)" / "Doukyuusei2_22cc_K_0.1.zip", "korean_font.bmp", fonts_dir / "anex86_동급생2폰트.bmp"),
    ]
    copied = 0
    for zpath, member, dst in extractions:
        if zpath.exists():
            try:
                with zipfile.ZipFile(zpath) as z:
                    dst.write_bytes(z.read(member))
                    hangul_name_patch.patch_font_bmp_with_jamo(dst)
                    copied += 1
            except Exception as e:
                print(f"  [경고] 폰트 복사 실패 ({member}): {e}", file=sys.stderr)

    readme = """================================================================
  Nooch 1 / 2 / 3 (PC-98) 한국어 패치 HDI 사용법 (v1.1 Fontless)
================================================================

■ 포함 파일
  - Nooch 1 (한글패치).hdi  : Nooch 1 한국어 패치 부팅 HDI (폰트리스)
  - Nooch 2 (한글패치).hdi  : Nooch 2 한국어 패치 부팅 HDI (폰트리스)
  - Nooch 3 (한글패치).hdi  : Nooch 3 한국어 패치 부팅 HDI (폰트리스)
  - Nooch1/2/3_한글패처_v1.1.exe : 원본 .hdi/.fdi용 개별 한글패처
  - Nooch1/2/3_공략집.md    : 전체 씬 선택 순서 및 퍼즐 완전 공략집

■ 실행 방법 (Neko Project II / NP21/W / Anex86 공통 — 폰트 설정 불필요!)
  1) 에뮬레이터의 별도 한글 폰트(anex86.bmp) 설정 없이 기본 ROM 폰트 상태로 둡니다.
  2) [Harddisk] -> [SASI #1] / [IDE #0] (Anex86은 HDD1)에 한글패치 `.hdi`를 장착합니다.
  3) 리셋(또는 Start)하면 즉시 한글로 게임이 실행됩니다.

■ v1.1 수정 내역
  - Nooch 1/2/3 전수 검수로 확인된 미번역 가나/한자·깨진 1글자 메뉴 항목 전량 수정
  - Nooch 2 엔딩(SEEN200) 포스트-크레딧 에필로그 한글화 적용 및 SEEN083 비정상 바이트 제거
  - Nooch 3 좌/우 선택지, 1글자 메뉴(배/달/하늘/돌), 벽화 해독(문장 전체) 및 잔여 가나 수정

■ 주요 특징
  - 폰트리스(Fontless) PC-98 GAIJI 내장 엔진(KRFONT16.DAT) 적용: 외부 폰트 불필요
  - 주인공 기본 이름 '우메치요' 적용 + 2벌식 조합식 한글 이름 입력기 내장
  - 전체 시나리오 대사 + EXE 메뉴/시스템/에러 메시지 + 인게임 스태프롤(ENDING.TXT) + 매뉴얼(.DOC) 한글화
================================================================
"""
    (out_dir / "사용법.txt").write_text(readme, encoding="utf-8")
    print(f"  [패키징 완료] 폰트 {copied}종 + 사용법.txt -> {out_dir}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Nooch 1/2/3 PC-98 한글패치 HDI 자동 빌더")
    parser.add_argument("--game", required=True, choices=["1", "2", "3", "all"], help="빌드할 게임 선택")
    parser.add_argument("--base-dir", default=r"D:\Nooch", help="작업 루트 폴더 (기본: D:\\Nooch)")
    parser.add_argument("--out-dir", default=r"D:\Nooch\한글패치_결과", help="결과 저장 폴더")
    parser.add_argument("--glossary", default=r"D:\Nooch\hanpatch\glossary.json", help="용어집 JSON 경로")
    parser.add_argument("--kr-dir", default=r"D:\Nooch\hanpatch", help="번역 대사집(Nooch1/2/3_대사_KR.txt) 폴더")
    parser.add_argument("--roundtrip-test", action="store_true", help="번역본 없이 원본 그대로 라운드트립 무결성 테스트")
    args = parser.parse_args()

    base = Path(args.base_dir)
    out_dir = Path(args.out_dir)
    kr_dir = Path(args.kr_dir)
    glossary = Path(args.glossary)

    games = ["1", "2", "3"] if args.game == "all" else [args.game]
    for g in games:
        orig_hdi = base / "작업대상" / f"Nooch {g}.hdi"
        src_txt = base / f"Nooch{g}_대사.txt"
        kr_txt = None if args.roundtrip_test else (kr_dir / f"Nooch{g}_대사_KR.txt")
        out_hdi = out_dir / (f"Nooch {g} (테스트).hdi" if args.roundtrip_test else f"Nooch {g} (한글패치).hdi")

        if g == "1":
            patch_nooch1(orig_hdi, src_txt, kr_txt, glossary, out_hdi)
        elif g == "2":
            patch_nooch2(orig_hdi, src_txt, kr_txt, glossary, out_hdi)
        elif g == "3":
            patch_nooch3(orig_hdi, src_txt, kr_txt, glossary, out_hdi)

    if not args.roundtrip_test:
        package_fonts_and_readme(out_dir, base / "샘플")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
