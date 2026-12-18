#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_patch_bundle.py - Nooch 1·2·3 클린 한글패처 v1.0용 SHA-256 해시 패치 번들 생성기

저작권 클린 설계 (원본 게임 파일 / 일본어 원문 대사 / MS-DOS 시스템 파일 0바이트 포함):
  - meta.json             : 번들 버전 및 대상 게임 메타데이터
  - KRFONT16.DAT          : PC-98 폰트리스 GAIJI 한글 2,350자 + 자모 51자 비트맵 (76,832B)
  - data/n{g}_hash.json   : 원문 문자열의 단방향 SHA-256 해시 -> 한국어 번역문 매핑 테이블
"""

from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import gaiji_font_patch
import nooch_patcher


def _h2(text: str) -> str:
    """앞 2글자 단방향 해시 버킷 (24-bit hex)."""
    return hashlib.sha256(text[:2].encode("utf-8")).hexdigest()[:6]


def _hfull(text: str) -> str:
    """전체 문자열 단방향 SHA-256 해시 (64-bit hex)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _build_hash_table_for_game(game_num: int, nooch_dir: Path) -> dict:
    """원본/번역 대사집 + 용어집 + 추가번역에서 일본어 원문을 완전히 제거한 해시 매핑 테이블 생성."""
    glossary = nooch_patcher.load_glossary(nooch_dir / "hanpatch" / "glossary.json")
    extra_path = nooch_dir / "hanpatch" / "extra_translations.json"
    extra_all = json.loads(extra_path.read_text(encoding="utf-8-sig")) if extra_path.exists() else {}

    src_txt = nooch_dir / f"Nooch{game_num}_대사.txt"
    kr_txt = nooch_dir / "hanpatch" / f"Nooch{game_num}_대사_KR.txt"
    sec_maps, global_map = nooch_patcher.load_translation_maps(src_txt, kr_txt, glossary)

    # extra_translations.json 병합 (원문 키는 해시로만 변환)
    for jp, kr in extra_all.get(f"n{game_num}", {}).items():
        cleaned = nooch_patcher.clean_korean_line(kr, glossary)
        global_map[jp] = cleaned
        for sm in sec_maps.values():
            sm.setdefault(jp, cleaned)

    if game_num in (1, 2):
        # 1글자 한자 폴백("\nX\n" 및 "\r\nX\r\n")도 해시로 미리 등록
        fallback_entries: list[tuple[str, str]] = []
        for jp_ch, kr_w in nooch_patcher.SINGLE_KANJI_FALLBACK.items():
            fallback_entries.append((f"\n{jp_ch}\n", f"\n{kr_w}\n"))
            fallback_entries.append((f"\r\n{jp_ch}\r\n", f"\r\n{kr_w}\r\n"))

        def pack_map(kv_items: list[tuple[str, str]]) -> dict[str, list[list]]:
            buckets: dict[str, list[tuple[int, str, str]]] = {}
            seen_keys: set[tuple[int, str]] = set()
            for jp, kr in kv_items:
                if not jp:
                    continue
                L = len(jp)
                fh = _hfull(jp)
                if (L, fh) in seen_keys:
                    continue
                seen_keys.add((L, fh))
                buckets.setdefault(_h2(jp), []).append((L, fh, kr))
            # 긴 문자열 우선 매칭을 위해 내림차순 정렬
            out: dict[str, list[list]] = {}
            for bk, lst in buckets.items():
                lst.sort(key=lambda x: -x[0])
                out[bk] = [[x[0], x[1], x[2]] for x in lst]
            return out

        sec_hashed = {sec: pack_map(list(smap.items())) for sec, smap in sec_maps.items() if smap}
        glob_items = list(global_map.items()) + fallback_entries
        glob_hashed = pack_map(glob_items)
        return {
            "mode": "stream_hash_v1",
            "sections": sec_hashed,
            "global": glob_hashed,
        }

    else:
        # Nooch 3: 경계가 명확한 블록(title/menu/0xFF(...))이므로 full_hash -> kr 직접 매핑!
        sec_hashed: dict[str, dict[str, str]] = {}
        for sec, smap in sec_maps.items():
            if not smap:
                continue
            d: dict[str, str] = {}
            for jp, kr in smap.items():
                if jp and kr != jp:
                    d.setdefault(_hfull(jp), kr)
            if d:
                sec_hashed[sec] = d

        glob_hashed: dict[str, str] = {}
        for jp, kr in global_map.items():
            if jp and kr != jp:
                glob_hashed.setdefault(_hfull(jp), kr)
        for jp_ch, kr_w in nooch_patcher.SINGLE_KANJI_FALLBACK.items():
            glob_hashed.setdefault(_hfull(jp_ch), kr_w)

        return {
            "mode": "exact_hash_v1",
            "sections": sec_hashed,
            "global": glob_hashed,
        }


def build_bundle(
    font_bmp: Path,
    out_zip: Path,
    nooch_dir: Path = Path(r"D:\Project\Nooch"),
    target_game: int | None = None,
    version: str | None = None,
) -> Path:
    if version is None:
        version = "1.09" if target_game == 3 else "1.1"
    tag = f"Nooch {target_game} 전용 v{version} (Clean SHA-256 + FreeDOS98)" if target_game else f"Nooch 1·2·3 통합 v{version} (Clean SHA-256 + FreeDOS98)"
    print(f"[클린 패치 번들 빌드 ({tag})] 출력: {out_zip}")
    krfont16 = gaiji_font_patch.build_krfont16_dat(font_bmp)

    meta = {
        "version": version,
        "target_game": target_game,
        "format": "clean_sha256_v2",
        "freedos98": True,
    }

    games = [target_game] if target_game in (1, 2, 3) else [1, 2, 3]
    fd98_dir = SCRIPT_DIR / "fd98_template"
    fd98_files = ("cyl0.bin", "pbr.bin", "KERNEL.SYS", "COMMAND.COM", "HIMEMX.EXE")

    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        zf.writestr("meta.json", json.dumps(meta, ensure_ascii=False, indent=2))
        zf.writestr("KRFONT16.DAT", krfont16)
        if fd98_dir.exists():
            for fn in fd98_files:
                fp = fd98_dir / fn
                if fp.exists():
                    zf.writestr(f"fd98/{fn}", fp.read_bytes())
            print("  FreeDOS(98) 오픈소스 부트 템플릿 포함 완료 (GPLv2, MS-DOS 파일 0B)")
        for g in games:
            htbl = _build_hash_table_for_game(g, nooch_dir)
            raw_json = json.dumps(htbl, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            zf.writestr(f"data/n{g}_hash.json", raw_json)
            print(f"  Nooch {g} 해시 테이블 생성 완료: {len(raw_json):,}B (원문 0B, MS-DOS 파일 0B)")

    sz = out_zip.stat().st_size
    print(f"  [완료] {out_zip} ({sz:,} bytes / {sz / 1048576:.2f} MB)")
    return out_zip


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--game", type=int, choices=[1, 2, 3], default=None, help="특정 게임 전용 번들 빌드 (미지정 시 1·2·3 각각 생성)")
    ap.add_argument("--version", type=str, default=None, help="번들 버전 문자열 (예: 1.1, 1.09)")
    args = ap.parse_args()
    font_bmp = (
        Path(r"D:\Project\Nooch\한글패치_결과\anex86.bmp")
        if Path(r"D:\Project\Nooch\한글패치_결과\anex86.bmp").exists()
        else Path(r"D:\Nooch\한글패치_결과\anex86.bmp")
    )
    if args.game:
        build_bundle(font_bmp, SCRIPT_DIR / f"patch_bundle_n{args.game}.zip", target_game=args.game, version=args.version)
    else:
        for g in (1, 2, 3):
            build_bundle(font_bmp, SCRIPT_DIR / f"patch_bundle_n{g}.zip", target_game=g, version=args.version)
