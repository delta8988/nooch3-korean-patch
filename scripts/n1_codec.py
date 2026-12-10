#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Nooch 1 (NOOCH.EXE) text codec, reverse-engineered from the decoder at
code offset 0xC871 in NOOCH.EXE.

Encoded byte stream (one SEEN*.TXT text area, no NULs):
  01 nn        -> dictionary word nn-1 from TEXT.MAP
  04 nn        -> numeric/format escape (kept as-is)
  E0..FF xx    -> Shift-JIS 2-byte char, copied
  A0..DF       -> half-width kana, expanded to full-width hiragana (82xx)
                  when present in the table, otherwise copied
  81..9F xx    -> Shift-JIS 2-byte char, copied
  80 hi lo     -> up to 7 chars: 2-bit lead codes (bits 15..0, MSB first),
                  each nonzero code c emits (0x80+c, next byte); 0 stops
  other <0x80  -> copied (script syntax, ASCII)

CLI 사용 예:
  python n1_codec.py SEEN1.TXT --dict TEXT.MAP -o SEEN1_decoded.txt
"""

import argparse
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HALF2HIRA = {}
_tbl = ('ｦを ｧぁ ｨぃ ｩぅ ｪぇ ｫぉ ｬゃ ｭゅ ｮょ ｯっ ｱあ ｲい ｳう ｴえ ｵお ｶか ｷき ｸく ｹけ ｺこ '
        'ｻさ ｼし ｽす ｾせ ｿそ ﾀた ﾁち ﾂつ ﾃて ﾄと ﾅな ﾆに ﾇぬ ﾈね ﾉの ﾊは ﾋひ ﾌふ ﾍへ ﾎほ '
        'ﾏま ﾐみ ﾑむ ﾒめ ﾓも ﾔや ﾕゆ ﾖよ ﾗら ﾘり ﾙる ﾚれ ﾛろ ﾜわ ﾝん')
for pair in _tbl.split():
    HALF2HIRA[pair[0].encode('cp932')[0]] = pair[1].encode('cp932')


def load_dict(path):
    d = open(path, 'rb').read()
    n = int.from_bytes(d[:2], 'little')
    words = d[2:].split(b'\n')
    return n, words


def decode(data, words=None):
    """Return list of tokens: ('raw', bytes) for plain SJIS/ASCII output,
    ('dict', n) and ('esc4', n)."""
    out = []
    i = 0
    buf = bytearray()

    def flush():
        if buf:
            out.append(('raw', bytes(buf)))
            buf.clear()
    while i < len(data):
        b = data[i]
        if b == 0x01:
            flush(); out.append(('dict', data[i + 1])); i += 2
        elif b == 0x04:
            flush(); out.append(('esc4', data[i + 1])); i += 2
        elif b > 0xDF:
            buf += data[i:i + 2]; i += 2
        elif b >= 0xA0:
            buf += HALF2HIRA.get(b, bytes([b])); i += 1
        elif b > 0x80:
            buf += data[i:i + 2]; i += 2
        elif b == 0x80:
            w = data[i + 1] | data[i + 2] << 8
            i += 3
            for sh in range(14, -1, -2):
                c = (w >> sh) & 3
                if c == 0:
                    break
                buf.append(0x80 + c); buf.append(data[i]); i += 1
        else:
            buf.append(b); i += 1
    flush()
    return out


def text_start(data):
    i = data.find(b'I0')
    assert i >= 0
    return i


def render(tokens, words=None):
    s = []
    for k, v in tokens:
        if k == 'raw':
            s.append(v.decode('cp932', 'replace'))
        elif k == 'dict':
            w = words[v - 1].decode('cp932', 'replace') if words else ''
            s.append('{%d:%s}' % (v, w))
        else:
            s.append('{$%02x}' % v)
    return ''.join(s)


def main():
    parser = argparse.ArgumentParser(description="Nooch 1 (SEEN*.TXT) 압축 텍스트 디코더")
    parser.add_argument("input", help="SEEN*.TXT 파일 경로")
    parser.add_argument("--dict", default=None, help="TEXT.MAP 사전 파일 경로 (선택)")
    parser.add_argument("-o", "--output", default=None, help="디코딩 텍스트 저장 경로 (생략 시 표준출력)")
    args = parser.parse_args()

    raw = Path(args.input).read_bytes()
    words = load_dict(args.dict)[1] if args.dict else None
    start = text_start(raw)
    text = render(decode(raw[start:], words), words)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
        print(f"디코딩 완료: {args.output} ({len(text):,}자)")
    else:
        print(text)


if __name__ == '__main__':
    main()
