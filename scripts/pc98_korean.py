#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pc98_korean.py - PC-98 공용 한글 폰트(anex86.bmp / ThinDungGeunMo.bmp / 굴림체.bmp) 전용 인코더·디코더

원리 (동급생 2 / 디자이어 / 러스티 / 나디아 등 국내 PC-98 한글패치 공용 표준):
- KS X 1001 완성형 한글 2,350자 (EUC-KR 0xB0A1 ~ 0xC8FE)
  -> 최상위 비트 제거 (& 0x7F -> JIS 0x3021 ~ 0x487E)
  -> JIS X 0208 -> Shift-JIS 변환 (0x889F ~ 0x94FC)
- 문장부호·숫자·영문·공백은 게임 스크립트 명령어(ASCII `()`, `*`, `{}` 등)와 충돌하지 않도록
  전각 Shift-JIS(0x8140..0x829A)로 안전 변환
- KS X 1001(2350자)에 없는 확장 한글(CP949 전용 음절)은 유사 발음/초성 기반 안전 대체하여 깨짐 방지

사용 예:
  python pc98_korean.py encode "안녕, 피릴! ★★"
  python pc98_korean.py decode 8ea088c88143814094468c8d8149
"""

import argparse
import sys
import unicodedata

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# ASCII 및 자주 쓰는 유니코드 기호 -> PC-98 안전 전각 Shift-JIS 매핑
PUNCT_MAP = {
    " ": "　",
    "!": "！",
    "?": "？",
    ".": "．",
    ",": "，",
    ":": "：",
    ";": "；",
    "~": "～",
    "〜": "～",
    "-": "－",
    "—": "－",
    "―": "－",
    "─": "－",
    "…": "・・・",
    "‥": "・・",
    "·": "・",
    "(": "（",
    ")": "）",
    "[": "［",
    "]": "］",
    "{": "｛",
    "}": "｝",
    "<": "＜",
    ">": "＞",
    '"': "”",
    "“": "「",
    "”": "」",
    "'": "’",
    "‘": "’",
    "’": "’",
    "/": "／",
    "\\": "＼",
    "+": "＋",
    "=": "＝",
    "*": "＊",
    "%": "％",
    "&": "＆",
    "#": "＃",
    "@": "＠",
    "$": "＄",
    "_": "＿",
    "|": "｜",
    "^": "＾",
    "`": "‘",
    "♥": "♡",
    "♪": "♪",
    "★": "★",
    "☆": "☆",
    "「": "「",
    "」": "」",
    "『": "『",
    "』": "』",
    "【": "【",
    "】": "】",
    "、": "，",
    "。": "．",
    "・": "・",
    "ー": "－",
    "　": "　",
}

# ASCII 0-9, A-Z, a-z -> 전각 Shift-JIS
for _c in range(ord("0"), ord("9") + 1):
    PUNCT_MAP[chr(_c)] = chr(_c - 0x20 + 0xFF00)
for _c in range(ord("A"), ord("Z") + 1):
    PUNCT_MAP[chr(_c)] = chr(_c - 0x20 + 0xFF00)
for _c in range(ord("a"), ord("z") + 1):
    PUNCT_MAP[chr(_c)] = chr(_c - 0x20 + 0xFF00)

# 자주 나오는 CP949 확장 한글 -> KS X 1001 대체표
HANGUL_FALLBACK = {
    "뷁": "뷕",
    "쓩": "슝",
    "쓔": "슈",
    "쪠": "째",
    "먕": "망",
    "냘": "날",
    "뇩": "녹",
    "눼": "네",
    "둉": "동",
    "뙇": "딱",
    "뙈": "돼",
    "뜐": "둔",
    "띡": "딕",
    "랸": "란",
    "럅": "랍",
    "룔": "롤",
    "먄": "만",
    "먈": "말",
    "멨": "멧",
    "몌": "메",
    "묨": "몸",
    "뮹": "뭉",
    "뱌": "바",
    "뱍": "박",
    "뱜": "밤",
    "볘": "베",
    "봘": "발",
    "붸": "베",
    "뷘": "빈",
    "뺘": "빠",
    "뺜": "빤",
    "뺭": "빵",
    "뼤": "뻬",
    "뾱": "뽁",
    "뿝": "붑",
    "섄": "센",
    "셥": "섭",
    "솼": "솽",
    "숌": "솜",
    "싀": "시",
    "쌥": "쌉",
    "쎠": "써",
    "쎼": "쎄",
    "쏀": "쎈",
    "쑬": "술",
    "씅": "승",
    "씐": "신",
    "씔": "실",
    "씪": "싹",
    "얫": "옛",
    "옜": "엣",
    "왱": "왱",
    "웱": "웤",
    "윾": "유",
    "읔": "으",
    "읕": "으",
    "읖": "으",
    "읗": "으",
    "잏": "이",
    "쟌": "잔",
    "쟐": "잘",
    "쟨": "잰",
    "젭": "접",
    "졔": "제",
    "죗": "젯",
    "줴": "제",
    "쥑": "직",
    "즁": "중",
    "짯": "짯",
    "쨘": "짠",
    "쨤": "짬",
    "쨴": "짼",
    "쩖": "찜",
    "쪈": "쩐",
    "쪔": "쩜",
    "쪵": "쪼",
    "쫍": "좁",
    "쫏": "쫓",
    "쫗": "좋",
    "쫫": "짭",
    "쬬": "쪼",
    "쬲": "쫀",
    "쭁": "종",
    "쭝": "중",
    "쭸": "쭘",
    "찠": "찍",
    "챡": "착",
    "챰": "참",
    "첑": "청",
    "쳉": "쳉",
    "촠": "촉",
    "촹": "창",
    "췍": "책",
    "칰": "치",
    "캭": "칵",
    "컁": "캉",
    "켁": "켁",
    "켕": "켕",
    "콱": "콱",
    "쾀": "캄",
    "큿": "큿",
    "킄": "크",
    "킈": "키",
    "탸": "타",
    "턍": "탕",
    "텬": "턴",
    "톄": "테",
    "퇀": "탄",
    "퉤": "테",
    "튓": "튐",
    "틍": "퉁",
    "팤": "팍",
    "퍅": "팍",
    "펏": "펏",
    "퐈": "파",
    "퐝": "팡",
    "푠": "편",
    "풰": "페",
    "퓩": "푹",
    "픗": "풋",
    "핡": "할",
    "핱": "핫",
    "햣": "핫",
    "헑": "헉",
    "헿": "헤",
    "혱": "행",
    "홰": "화",
    "훍": "흙",
    "훕": "흡",
    "훵": "횡",
    "휭": "횡",
    "힁": "힝",
    "힇": "히",
}


def jis_to_sjis(j1: int, j2: int) -> bytes:
    """JIS X 0208 (0x21..0x7E, 0x21..0x7E) -> Shift-JIS 2바이트"""
    if j1 & 1:
        s1 = (j1 - 0x21) // 2 + 0x81
        s2 = j2 + 0x1F
        if s2 >= 0x7F:
            s2 += 1
    else:
        s1 = (j1 - 0x22) // 2 + 0x81
        s2 = j2 + 0x7E
    if s1 >= 0xA0:
        s1 += 0x40
    return bytes([s1, s2])


def sjis_to_jis(s1: int, s2: int) -> tuple[int, int] | None:
    if 0x81 <= s1 <= 0x9F:
        j1 = (s1 - 0x81) * 2 + 0x21
    elif 0xE0 <= s1 <= 0xEF:
        j1 = (s1 - 0xE0) * 2 + 0x5F
    else:
        return None
    if 0x40 <= s2 <= 0x7E:
        j2 = s2 - 0x1F
    elif 0x80 <= s2 <= 0x9E:
        j2 = s2 - 0x20
    elif 0x9F <= s2 <= 0xFC:
        j1 += 1
        j2 = s2 - 0x7E
    else:
        return None
    return j1, j2


def _nearest_ks_hangul(ch: str) -> str:
    """KS X 1001에 없는 확장 한글 음절을 가장 비슷한 완성형 음절로 대체"""
    if ch in HANGUL_FALLBACK:
        fb = HANGUL_FALLBACK[ch]
        try:
            fb.encode("euc-kr")
            return fb
        except UnicodeEncodeError:
            pass
    code = ord(ch)
    if 0xAC00 <= code <= 0xD7A3:
        s_idx = code - 0xAC00
        cho = s_idx // 588
        jung = (s_idx % 588) // 28
        jong = s_idx % 28
        # 1) 종성 제거 시도
        cand = chr(0xAC00 + cho * 588 + jung * 28)
        try:
            cand.encode("euc-kr")
            return cand
        except UnicodeEncodeError:
            pass
        # 2) 모음 단순화 (복합모음 -> 기본모음)
        vowel_map = {1: 0, 3: 2, 5: 4, 7: 6, 9: 0, 10: 1, 11: 8, 14: 4, 15: 5, 16: 13, 19: 18}
        j2 = vowel_map.get(jung, 0)
        for j_try in (j2, 0):
            for f_try in (jong, 0):
                cand = chr(0xAC00 + cho * 588 + j_try * 28 + f_try)
                try:
                    cand.encode("euc-kr")
                    return cand
                except UnicodeEncodeError:
                    pass
    return "？"


def encode_char_pc98(ch: str, keep_ascii: bool = False) -> bytes:
    """단일 유니코드 문자를 PC-98 공용 한글 폰트 Shift-JIS 바이트로 변환"""
    if ch in ("\r", "\n", "\t"):
        return ch.encode("ascii")

    # 1) 한글 음절 (가~힣)
    if "\uAC00" <= ch <= "\uD7A3":
        try:
            euc = ch.encode("euc-kr")
        except UnicodeEncodeError:
            euc = _nearest_ks_hangul(ch).encode("euc-kr", errors="replace")
        if len(euc) == 2 and 0xB0 <= euc[0] <= 0xC8 and 0xA1 <= euc[1] <= 0xFE:
            return jis_to_sjis(euc[0] & 0x7F, euc[1] & 0x7F)

    # 2) 한글 자모 단독 (ㅋ, ㅎ, ㅠ 등 -> 안전한 기호 또는 유사 처리)
    if "\u3131" <= ch <= "\u3163":
        jamo_map = {"ㅋ": "크", "ㅎ": "흐", "ㅠ": "유", "ㅜ": "우", "ㅇ": "응", "ㄷ": "덜"}
        if ch in jamo_map:
            return encode_char_pc98(jamo_map[ch], keep_ascii=keep_ascii)
        return "・".encode("cp932")

    # 3) ASCII 유지 옵션 (순수 텍스트 파일용)
    if keep_ascii and 0x20 <= ord(ch) <= 0x7E:
        return ch.encode("ascii")

    # 4) 안전 전각 기호/영문/숫자 매핑
    if ch in PUNCT_MAP:
        mapped = PUNCT_MAP[ch]
        return b"".join(mapped_c.encode("cp932", errors="replace") for mapped_c in mapped)

    # 5) 일본어/전각 기호 중 CP932 지원 문자
    try:
        raw = ch.encode("cp932")
        # 2바이트 JIS 기호 영역(0x81..0x84)만 허용 (0x88..0x94는 한글 폰트로 덮여있음!)
        if len(raw) == 2 and raw[0] in (0x81, 0x82, 0x83, 0x84, 0x87):
            return raw
        if len(raw) == 1 and 0x20 <= raw[0] <= 0x7E:
            return PUNCT_MAP.get(chr(raw[0]), "　").encode("cp932")
    except UnicodeEncodeError:
        pass

    return "　".encode("cp932")


def encode_pc98_korean(
    text: str,
    var_token: bytes | None = None,
    var_placeholder: str = "★★",
    keep_ascii: bool = False,
) -> bytes:
    """한국어 문자열 전체를 PC-98 공용 한글 폰트 Shift-JIS 바이트로 인코딩.
    var_placeholder(예: '★★')가 있으면 var_token 바이트로 치환해 보존합니다.
    """
    text = unicodedata.normalize("NFC", text)
    if var_token is not None and var_placeholder in text:
        parts = text.split(var_placeholder)
        return var_token.join(encode_pc98_korean(p, None, var_placeholder, keep_ascii) for p in parts)

    out = bytearray()
    for ch in text:
        out += encode_char_pc98(ch, keep_ascii=keep_ascii)
    return bytes(out)


def decode_pc98_korean(data: bytes) -> str:
    """PC-98 공용 한글 폰트 Shift-JIS 바이트를 UTF-8 한국어 문자열로 디코딩 (검증용)"""
    out = []
    i = 0
    n = len(data)
    while i < n:
        b = data[i]
        if (0x81 <= b <= 0x9F or 0xE0 <= b <= 0xEF) and i + 1 < n:
            res = sjis_to_jis(b, data[i + 1])
            if res and 0x30 <= res[0] <= 0x48:
                try:
                    out.append(bytes([res[0] | 0x80, res[1] | 0x80]).decode("euc-kr"))
                    i += 2
                    continue
                except UnicodeDecodeError:
                    pass
            out.append(data[i : i + 2].decode("cp932", errors="replace"))
            i += 2
        else:
            out.append(chr(b) if b < 0x80 else f"<{b:02X}>")
            i += 1
    return "".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description="PC-98 공용 한글 폰트 Shift-JIS 인코더/디코더")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_enc = sub.add_parser("encode")
    p_enc.add_argument("text")
    p_dec = sub.add_parser("decode")
    p_dec.add_argument("hexstr")
    args = parser.parse_args()

    if args.cmd == "encode":
        b = encode_pc98_korean(args.text)
        print("HEX:", b.hex())
        print("ROUNDTRIP:", decode_pc98_korean(b))
    else:
        print(decode_pc98_korean(bytes.fromhex(args.hexstr)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
