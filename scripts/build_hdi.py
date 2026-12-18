# -*- coding: utf-8 -*-
"""
Nooch 1/2/3 (Bonbeebonbon, PC-98): multi-disk FDI -> one bootable HDI per game.

Boot area (cylinder 0 NEC IPL, partition table, MS-DOS 6.20 boot sector) and the
DOS system files are taken from a working template HDI.  Game files are read
straight from the original FDI images in this folder.

Usage:  python build_hdi.py [template.hdi]
"""
import glob
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_TEMPLATE = glob.glob(glob.escape(
    'D:/[ROMs]/DGLauncher(PC98 Adult)/Games/') + '*Bonbee*1994*3*/*.hdi')
BS = chr(92)

# ---------------------------------------------------------------- FAT reading
def read_fat_volume(buf, off):
    if off < 0 or off + 64 > len(buf):
        raise ValueError(f'FAT volume offset out of range: {off}')
    b = buf[off:off + 64]
    bps = struct.unpack_from('<H', b, 11)[0]
    spc = b[13]
    res = struct.unpack_from('<H', b, 14)[0]
    nf = b[16]
    root = struct.unpack_from('<H', b, 17)[0]
    tot = struct.unpack_from('<H', b, 19)[0] or struct.unpack_from('<I', b, 32)[0]
    spf = struct.unpack_from('<H', b, 22)[0]
    if bps not in (128, 256, 512, 1024, 2048, 4096) or spc == 0 or nf == 0 or spf == 0 or tot == 0:
        raise ValueError(f'Invalid FAT BPB at {off}: bps={bps}, spc={spc}, nf={nf}, spf={spf}, tot={tot}')
    bp = dict(bps=bps, spc=spc, res=res, nf=nf, root=root, tot=tot, spf=spf)
    fatoff = off + bp['res'] * bp['bps']
    rootoff = fatoff + bp['nf'] * bp['spf'] * bp['bps']
    dataoff = rootoff + bp['root'] * 32
    cs = bp['spc'] * bp['bps']
    ncl = (bp['tot'] - bp['res'] - bp['nf'] * bp['spf']
           - (bp['root'] * 32 + bp['bps'] - 1) // bp['bps']) // bp['spc']
    fat16 = ncl >= 4085
    eoc = 0xFFF8 if fat16 else 0xFF8

    def nxt(c):
        if fat16:
            return struct.unpack_from('<H', buf, fatoff + 2 * c)[0]
        o = fatoff + c * 3 // 2
        v = buf[o] | buf[o + 1] << 8
        return v >> 4 if c & 1 else v & 0xFFF

    def chain(c, size=None):
        out = bytearray(); seen = set()
        while 2 <= c < eoc and c not in seen:
            seen.add(c)
            o = dataoff + (c - 2) * cs
            out += buf[o:o + cs]
            c = nxt(c)
        return bytes(out if size is None else out[:size])

    def walk(raw=None, path=''):
        if raw is None:
            raw = buf[rootoff:dataoff]
        for i in range(0, len(raw), 32):
            e = bytes(raw[i:i + 32])
            if len(e) < 32 or e[0] == 0:
                break
            if e[0] == 0xE5 or e[11] == 0x0F:
                continue
            nm = name83(e)
            if nm in ('.', '..'):
                continue
            a = e[11]; c = struct.unpack_from('<H', e, 26)[0]
            sz = struct.unpack_from('<I', e, 28)[0]
            if a & 0x08:
                continue
            if a & 0x10:
                yield dict(kind='D', path=path + nm, entry=e)
                yield from walk(chain(c), path + nm + BS)
                continue
            yield dict(kind='F', path=path + nm, entry=e, data=chain(c, sz))
    return bp, walk


def name83(e):
    raw = bytearray(e[0:11])
    if raw[0] == 0x05:
        raw[0] = 0xE5
    n = raw[0:8].decode('cp932', 'replace').rstrip()
    x = raw[8:11].decode('cp932', 'replace').rstrip()
    return n + ('.' + x if x else '')


def read_fdi(path):
    d = open(path, 'rb').read()
    hs = struct.unpack_from('<I', d, 8)[0]
    img = d[hs:]
    _, walk = read_fat_volume(img, 0)
    return [f for f in walk() if f['kind'] == 'F']


# ------------------------------------------------------------- template disk
class Template:
    def __init__(self, path):
        d = open(path, 'rb').read()
        h = struct.unpack_from('<8I', d, 0)
        self.hs, self.ss, self.spt, self.heads = h[2], h[4], h[5], h[6]
        assert (self.ss, self.spt, self.heads) == (512, 17, 4), h
        img = d[self.hs:]
        self.cylbytes = self.spt * self.heads * self.ss          # 34816
        self.cyl0 = img[:self.cylbytes]                            # NEC IPL + partition table
        pt = img[self.ss:self.ss + 32]
        assert pt[0] == 0xA1 and struct.unpack_from('<H', pt, 10)[0] == 1, 'unexpected partition'
        self.pbr = img[self.cylbytes:self.cylbytes + 1024]         # MS-DOS 6.20 boot sector
        assert self.pbr[3:11] == b'NEC  6.2', self.pbr[3:11]
        bp, walk = read_fat_volume(img, self.cylbytes)
        self.bp = bp
        # FAT[0] media ID: NEC DOS uses 0xFE here even though the BPB says 0xF8
        self.fat_id = img[self.cylbytes + bp['res'] * bp['bps']]
        root = {f['path'].upper(): f for f in walk() if BS not in f['path']}
        self.sysfiles = [root[n] for n in ('IO.SYS', 'MSDOS.SYS', 'COMMAND.COM', 'HIMEM.SYS')]
        self.batkey = root.get('BATKEY.COM')


# --------------------------------------------------------------- FAT12 writer
class Node:
    def __init__(self, name, entry=None, data=None, is_dir=False):
        self.name, self.entry, self.data, self.is_dir = name, entry, data, is_dir
        self.children = []
        self.cluster = 0

    def add(self, child):
        key = child.name.upper()
        for i, c in enumerate(self.children):
            if c.name.upper() == key:
                self.children[i] = child          # later copy wins (COPY semantics)
                return child
        self.children.append(child)
        return child

    def mkdir(self, name):
        for c in self.children:
            if c.is_dir and c.name.upper() == name.upper():
                return c
        return self.add(Node(name, is_dir=True))


DOS_TIME = (12 << 11) | (0 << 5)
DOS_DATE = ((1993 - 1980) << 9) | (1 << 5) | 1


def make_entry(name, attr, cluster, size, time=DOS_TIME, date=DOS_DATE):
    if name in ('.', '..'):
        raw = name.encode().ljust(11, b' ')
    else:
        base, _, ext = name.partition('.')
        raw = base.encode('cp932').ljust(8, b' ') + ext.encode('cp932').ljust(3, b' ')
    assert len(raw) == 11, name
    if raw[0] == 0xE5:
        raw = b'\x05' + raw[1:]
    e = bytearray(32)
    e[0:11] = raw; e[11] = attr
    struct.pack_into('<HHHI', e, 22, time, date, cluster, size)
    struct.pack_into('<I', e, 28, size)
    return e


def text_file(name, text):
    data = text.replace('\n', '\r\n').encode('cp932')
    return Node(name, make_entry(name, 0x20, 0, len(data)), data)


def build_hdi(tpl, root, out_path, label, free_mb=2):
    if isinstance(tpl, UniversalTemplate):
        return build_hdi_universal(tpl, root, out_path, label, free_mb=free_mb)
    bps, spc = 1024, 4
    cs = bps * spc
    root_entries = tpl.bp['root']                     # 768
    root_secs = root_entries * 32 // bps

    def clusters_for(node):
        if node.is_dir:
            n = (len(node.children) + 2) * 32
            return max(1, -(-n // cs)) + sum(clusters_for(c) for c in node.children)
        return -(-len(node.data) // cs)

    need = sum(clusters_for(c) for c in root.children)
    need += free_mb * 1024 * 1024 // cs
    # choose cylinder count: partition = cylinders 1..cyl-1, 34 logical sectors each
    cyl = 2
    while True:
        tot = (cyl - 1) * 34
        spf = -(-((tot // spc + 2) * 3 // 2 + 1) // bps)
        ncl = (tot - 1 - 2 * spf - root_secs) // spc
        if ncl >= need:
            break
        cyl += 1
    assert ncl < 4085, 'volume would need FAT16; enlarge cluster size'

    part = bytearray(tot * bps)
    fat = [0] * (ncl + 2)
    fat[0], fat[1] = 0xFF8, 0xFFF
    data_off = (1 + 2 * spf + root_secs) * bps
    nextc = [2]

    def alloc(nbytes):
        n = -(-nbytes // cs)
        if n == 0:
            return 0
        first = nextc[0]
        for i in range(n):
            c = first + i
            fat[c] = c + 1 if i < n - 1 else 0xFFF
        nextc[0] += n
        assert nextc[0] <= ncl + 2, 'disk full'
        return first

    def put(cluster, data):
        o = data_off + (cluster - 2) * cs
        part[o:o + len(data)] = data

    # system files first, contiguous from cluster 2 (required by the boot sector)
    def place(node):
        if node.is_dir:
            node.cluster = alloc((len(node.children) + 2) * 32)
            for c in node.children:
                place(c)
        else:
            node.cluster = alloc(len(node.data))
            if node.cluster:
                put(node.cluster, node.data)
    for c in root.children:
        place(c)

    def dir_bytes(node, parent_cluster):
        out = bytearray()
        if parent_cluster is not None:
            out += make_entry('.', 0x10, node.cluster, 0)
            out += make_entry('..', 0x10, parent_cluster, 0)
        for c in node.children:
            if c.is_dir:
                e = make_entry(c.name, 0x10, c.cluster, 0)
            else:
                e = bytearray(c.entry)
                struct.pack_into('<H', e, 26, c.cluster)
                struct.pack_into('<I', e, 28, len(c.data))
                e[12:22] = bytes(10)
            out += e
        return out

    def write_dirs(node, parent_cluster):
        for c in node.children:
            if c.is_dir:
                put(c.cluster, dir_bytes(c, parent_cluster))
                write_dirs(c, c.cluster)
    rootdir = dir_bytes(root, None)
    assert len(rootdir) <= root_entries * 32
    part[(1 + 2 * spf) * bps:(1 + 2 * spf) * bps + len(rootdir)] = rootdir
    write_dirs(root, 0)

    fatb = bytearray(spf * bps)
    for c in range(0, ncl + 2, 2):
        a = fat[c]; b = fat[c + 1] if c + 1 < len(fat) else 0
        o = c * 3 // 2
        fatb[o] = a & 0xFF; fatb[o + 1] = (a >> 8) | ((b & 0xF) << 4); fatb[o + 2] = b >> 4
    fatb[0] = tpl.fat_id
    part[bps:bps + len(fatb)] = fatb
    part[bps + spf * bps:bps + spf * bps + len(fatb)] = fatb

    pbr = bytearray(tpl.pbr)
    struct.pack_into('<H', pbr, 0x13, tot)
    struct.pack_into('<H', pbr, 0x16, spf)
    struct.pack_into('<I', pbr, 0x27, (sum(label.encode()) * 0x10001 + tot) & 0xFFFFFFFF)
    pbr[0x2B:0x36] = label.encode().ljust(11, b' ')[:11]
    # NEC boot code keeps a precomputed copy of the first data sector (in 512-byte
    # units from the partition start) at 0x42; it must match the new FAT size.
    tpl_first = (tpl.bp['res'] + tpl.bp['nf'] * tpl.bp['spf']
                 + tpl.bp['root'] * 32 // bps) * (bps // 512)
    assert struct.unpack_from('<H', tpl.pbr, 0x42)[0] == tpl_first, 'template PBR layout'
    struct.pack_into('<H', pbr, 0x42, (1 + 2 * spf + root_secs) * (bps // 512))
    part[0:1024] = pbr

    cyl0 = bytearray(tpl.cyl0)
    struct.pack_into('<H', cyl0, 512 + 14, cyl - 1)     # partition end cylinder

    datasize = cyl * tpl.cylbytes
    hdr = bytearray(4096)
    struct.pack_into('<8I', hdr, 0, 0, 0, 4096, datasize, 512, 17, 4, cyl)
    with open(out_path, 'wb') as f:
        f.write(hdr); f.write(cyl0); f.write(part)
    used = nextc[0] - 2
    print(f'  -> {out_path}\n     {cyl} cylinders, {(4096 + datasize) / 1048576:.2f} MB, '
          f'{used}/{ncl} clusters used ({(ncl - used) * cs // 1024} KB free)')


# ---------------------------------------------- universal FAT12/FAT16 builder
class UniversalTemplate:
    """임의의 PC-98 지오메트리(ss=256/512/1024, sp=17/33, hd=4/8/16, FAT12/FAT16)
    및 오픈소스 FreeDOS(98) 템플릿을 모두 지원하는 범용 HDI 템플릿."""

    def __init__(
        self,
        ss: int,
        spt: int,
        heads: int,
        prefix_bytes: bytes,
        pbr: bytes,
        bp: dict,
        fat_id: int,
        sysfiles: list,
        batkey=None,
        pt_off: int | None = None,
        pt_idx: int = 0,
        sc: int = 1,
        is_fat16: bool = False,
        is_freedos: bool = False,
    ):
        self.ss = ss
        self.spt = spt
        self.heads = heads
        self.cylbytes = ss * spt * heads
        self.prefix_bytes = prefix_bytes
        self.cyl0 = prefix_bytes[:self.cylbytes]
        self.pbr = pbr
        self.bp = dict(bp)
        self.fat_id = fat_id
        self.sysfiles = list(sysfiles)
        self.batkey = batkey
        self.pt_off = pt_off
        self.pt_idx = pt_idx
        self.sc = sc
        self.is_fat16 = is_fat16
        self.is_freedos = is_freedos

    @classmethod
    def from_disk_image(
        cls,
        buf: bytes,
        hs: int,
        ss: int,
        spt: int,
        heads: int,
        poff: int,
        pt_off: int | None = None,
        pt_idx: int = 0,
        sc: int = 1,
    ):
        cylbytes = ss * spt * heads
        bp, walk = read_fat_volume(buf, poff)
        items = list(walk())
        ncl_orig = (
            bp['tot'] - bp['res'] - bp['nf'] * bp['spf']
            - (bp['root'] * 32 + bp['bps'] - 1) // bp['bps']
        ) // bp['spc']
        is_fat16 = ncl_orig >= 4085
        pbr_len = max(1024, bp['res'] * bp['bps'])
        pbr = bytes(buf[poff : poff + pbr_len])
        fat_off = poff + bp['res'] * bp['bps']
        fat_id = buf[fat_off] if fat_off < len(buf) else 0xF8
        prefix_bytes = bytes(buf[hs:poff]) if poff > hs else b''
        root_map = {
            f['path'].upper(): f for f in items if f['kind'] == 'F' and BS not in f['path']
        }
        sys_order = (
            'IO.SYS', 'MSDOS.SYS', 'KERNEL.SYS', 'COMMAND.COM',
            'HIMEM.SYS', 'HIMEMX.EXE',
        )
        sysfiles = [root_map[n] for n in sys_order if n in root_map]
        batkey = root_map.get('BATKEY.COM')
        is_freedos = pbr[3:10] == b'FreeDOS' or ('KERNEL.SYS' in root_map and 'IO.SYS' not in root_map)
        return cls(
            ss=ss, spt=spt, heads=heads,
            prefix_bytes=prefix_bytes, pbr=pbr, bp=bp, fat_id=fat_id,
            sysfiles=sysfiles, batkey=batkey,
            pt_off=pt_off, pt_idx=pt_idx, sc=sc,
            is_fat16=is_fat16, is_freedos=is_freedos,
        )

    @classmethod
    def from_freedos98(
        cls,
        cyl0: bytes,
        pbr: bytes,
        kernel_sys: bytes,
        command_com: bytes,
        himemx_exe: bytes | None = None,
    ):
        ss, spt, heads = 512, 17, 8
        bp = dict(bps=512, spc=4, res=2, nf=2, root=512, tot=0, spf=0)
        sysfiles = [
            {'kind': 'F', 'path': 'KERNEL.SYS', 'entry': make_entry('KERNEL.SYS', 0x27, 0, len(kernel_sys)), 'data': kernel_sys},
            {'kind': 'F', 'path': 'COMMAND.COM', 'entry': make_entry('COMMAND.COM', 0x20, 0, len(command_com)), 'data': command_com},
        ]
        if himemx_exe:
            sysfiles.append(
                {'kind': 'F', 'path': 'HIMEMX.EXE', 'entry': make_entry('HIMEMX.EXE', 0x20, 0, len(himemx_exe)), 'data': himemx_exe}
            )
        return cls(
            ss=ss, spt=spt, heads=heads,
            prefix_bytes=cyl0, pbr=pbr, bp=bp, fat_id=0xF8,
            sysfiles=sysfiles, batkey=None,
            pt_off=ss, pt_idx=0, sc=1,
            is_fat16=True, is_freedos=True,
        )


def build_hdi_universal(tpl: UniversalTemplate, root: Node, out_path: str, label: str, free_mb: int = 2):
    bps = tpl.bp['bps']
    spc = tpl.bp['spc']
    res = max(1, tpl.bp['res'])
    nf = max(1, tpl.bp['nf'])
    root_entries = max(512, tpl.bp['root'])
    # 루트 항목이 넘치지 않도록 여유 확보
    min_root = ((len(root.children) + 16) + 31) // 32 * 32
    if min_root > root_entries:
        root_entries = min_root
    # root_secs가 정수 섹터가 되도록 정렬
    per_sec = bps // 32
    if root_entries % per_sec:
        root_entries = ((root_entries + per_sec - 1) // per_sec) * per_sec
    root_secs = root_entries * 32 // bps

    if tpl.cylbytes % bps != 0:
        raise ValueError(f'실린더 크기({tpl.cylbytes})가 논리 섹터 크기({bps})의 배수가 아닙니다.')
    secs_per_cyl = tpl.cylbytes // bps
    fat16 = tpl.is_fat16

    def calc_need(cur_spc: int) -> int:
        cs = bps * cur_spc
        def clusters_for(node):
            if node.is_dir:
                n = (len(node.children) + 2) * 32
                return max(1, -(-n // cs)) + sum(clusters_for(c) for c in node.children)
            return -(-len(node.data) // cs)
        return sum(clusters_for(c) for c in root.children) + free_mb * 1024 * 1024 // cs

    need = calc_need(spc)
    if not fat16:
        while need >= 4080 and spc < 64:
            spc *= 2
            need = calc_need(spc)
        if need >= 4080:
            fat16 = True

    cs = bps * spc
    min_ncl = max(need, 4096) if fat16 else need
    part_cyls = 1
    while True:
        tot = part_cyls * secs_per_cyl
        if fat16:
            spf = -(-((tot // spc + 2) * 2) // bps)
        else:
            spf = -(-((tot // spc + 2) * 3 // 2 + 1) // bps)
        ncl = (tot - res - nf * spf - root_secs) // spc
        if ncl >= min_ncl:
            if not fat16 and ncl >= 4085:
                if spc < 64:
                    spc *= 2
                    cs = bps * spc
                    need = calc_need(spc)
                    min_ncl = need
                    part_cyls = 1
                    continue
                fat16 = True
                min_ncl = max(need, 4096)
                continue
            if fat16 and ncl >= 65525:
                if spc < 64:
                    spc *= 2
                    cs = bps * spc
                    need = calc_need(spc)
                    min_ncl = max(need, 4096)
                    part_cyls = 1
                    continue
                raise ValueError('볼륨 크기가 FAT16 최대 한도를 초과했습니다.')
            break
        part_cyls += 1

    part = bytearray(tot * bps)
    fat = [0] * (ncl + 2)
    eoc_val = 0xFFFF if fat16 else 0xFFF
    fat[0] = (0xFF00 if fat16 else 0xF00) | (tpl.fat_id & 0xFF)
    fat[1] = eoc_val
    data_off = (res + nf * spf + root_secs) * bps
    nextc = [2]

    def alloc(nbytes):
        n = -(-nbytes // cs)
        if n == 0:
            return 0
        first = nextc[0]
        for i in range(n):
            c = first + i
            fat[c] = c + 1 if i < n - 1 else eoc_val
        nextc[0] += n
        assert nextc[0] <= ncl + 2, 'disk full'
        return first

    def put(cluster, data):
        o = data_off + (cluster - 2) * cs
        part[o:o + len(data)] = data

    def place(node):
        if node.is_dir:
            node.cluster = alloc((len(node.children) + 2) * 32)
            for c in node.children:
                place(c)
        else:
            node.cluster = alloc(len(node.data))
            if node.cluster:
                put(node.cluster, node.data)

    for c in root.children:
        place(c)

    def dir_bytes(node, parent_cluster):
        out = bytearray()
        if parent_cluster is not None:
            out += make_entry('.', 0x10, node.cluster, 0)
            out += make_entry('..', 0x10, parent_cluster, 0)
        for c in node.children:
            if c.is_dir:
                e = make_entry(c.name, 0x10, c.cluster, 0)
            else:
                e = bytearray(c.entry)
                struct.pack_into('<H', e, 26, c.cluster)
                struct.pack_into('<I', e, 28, len(c.data))
                e[12:22] = bytes(10)
            out += e
        return out

    def write_dirs(node, parent_cluster):
        for c in node.children:
            if c.is_dir:
                put(c.cluster, dir_bytes(c, parent_cluster))
                write_dirs(c, c.cluster)

    rootdir = dir_bytes(root, None)
    assert len(rootdir) <= root_entries * 32
    part[(res + nf * spf) * bps:(res + nf * spf) * bps + len(rootdir)] = rootdir
    write_dirs(root, 0)

    fatb = bytearray(spf * bps)
    if fat16:
        for c in range(ncl + 2):
            struct.pack_into('<H', fatb, c * 2, fat[c])
    else:
        for c in range(0, ncl + 2, 2):
            a = fat[c]
            b = fat[c + 1] if c + 1 < len(fat) else 0
            o = c * 3 // 2
            fatb[o] = a & 0xFF
            fatb[o + 1] = (a >> 8) | ((b & 0xF) << 4)
            fatb[o + 2] = b >> 4
    fatb[0] = tpl.fat_id & 0xFF
    for fi in range(nf):
        fo = (res + fi * spf) * bps
        part[fo:fo + len(fatb)] = fatb

    # PBR 갱신 (원본 부트 코드 보존)
    pbr = bytearray(tpl.pbr)
    if len(pbr) < res * bps:
        pbr += bytes(res * bps - len(pbr))
    struct.pack_into('<H', pbr, 0x0B, bps)
    pbr[0x0D] = spc
    struct.pack_into('<H', pbr, 0x0E, res)
    pbr[0x10] = nf
    struct.pack_into('<H', pbr, 0x11, root_entries)
    orig_tot16 = struct.unpack_from('<H', tpl.pbr, 0x13)[0]
    orig_tot32 = struct.unpack_from('<I', tpl.pbr, 0x20)[0]
    if tot >= 65536 or (orig_tot16 == 0 and orig_tot32 > 0) or tpl.is_freedos:
        struct.pack_into('<H', pbr, 0x13, 0)
        struct.pack_into('<I', pbr, 0x20, tot)
    else:
        struct.pack_into('<H', pbr, 0x13, tot)
        if orig_tot32:
            struct.pack_into('<I', pbr, 0x20, 0)
    struct.pack_into('<H', pbr, 0x16, spf)
    # 확장 BPB (0x26 == 0x29/0x28)가 있을 때만 볼륨 시리얼/라벨 갱신
    if len(pbr) >= 0x3E and pbr[0x26] in (0x28, 0x29):
        struct.pack_into('<I', pbr, 0x27, (sum(label.encode()) * 0x10001 + tot) & 0xFFFFFFFF)
        pbr[0x2B:0x36] = label.encode().ljust(11, b' ')[:11]
        if pbr[0x36:0x39] == b'FAT':
            pbr[0x36:0x3E] = b'FAT16   ' if fat16 else b'FAT12   '
    # FreeDOS(98) PBR 전용 사전계산 LBA 필드 (파티션 시작 기준 상대 섹터)
    if tpl.is_freedos and len(pbr) >= 0x55:
        root_rel = res + nf * spf
        data_rel = root_rel + root_secs
        struct.pack_into('<I', pbr, 0x47, root_rel)
        struct.pack_into('<H', pbr, 0x4B, root_secs)
        struct.pack_into('<I', pbr, 0x4D, res)
        struct.pack_into('<I', pbr, 0x51, data_rel)
    # NEC MS-DOS 5.0/6.20 부트섹터 전용 0x42 (물리 섹터 단위 첫 데이터 섹터)
    if not tpl.is_freedos and bps >= tpl.ss and bps % tpl.ss == 0 and len(tpl.pbr) >= 0x44:
        orig_first = (
            tpl.bp['res'] + tpl.bp['nf'] * tpl.bp['spf']
            + tpl.bp['root'] * 32 // bps
        ) * (bps // tpl.ss)
        if struct.unpack_from('<H', tpl.pbr, 0x42)[0] == orig_first:
            new_first = (res + nf * spf + root_secs) * (bps // tpl.ss)
            struct.pack_into('<H', pbr, 0x42, new_first)
    part[0:len(pbr)] = pbr

    prefix = bytearray(tpl.prefix_bytes)
    prefix_cyls = len(prefix) // tpl.cylbytes if tpl.cylbytes else 0
    end_cyl = tpl.sc + part_cyls - 1
    total_cyl = max(prefix_cyls + part_cyls, end_cyl + 1)
    if tpl.pt_off is not None and tpl.pt_off + tpl.pt_idx * 32 + 16 <= len(prefix):
        pe_off = tpl.pt_off + tpl.pt_idx * 32
        prefix[pe_off + 12] = tpl.spt - 1
        prefix[pe_off + 13] = tpl.heads - 1
        struct.pack_into('<H', prefix, pe_off + 14, end_cyl)
        if fat16 and (prefix[pe_off] & 0x7F) in (0x01, 0x11):
            prefix[pe_off] = (prefix[pe_off] & 0x80) | 0x21

    datasize = len(prefix) + len(part)
    # 실린더 경계 맞춤
    pad = (total_cyl * tpl.cylbytes) - datasize
    if pad > 0:
        part += bytes(pad)
        datasize += pad
    else:
        total_cyl = (datasize + tpl.cylbytes - 1) // tpl.cylbytes

    hdr = bytearray(4096)
    struct.pack_into('<8I', hdr, 0, 0, 0, 4096, datasize, tpl.ss, tpl.spt, tpl.heads, total_cyl)
    with open(out_path, 'wb') as f:
        f.write(hdr)
        f.write(prefix)
        f.write(part)
    used = nextc[0] - 2
    fs_str = 'FAT16' if fat16 else 'FAT12'
    print(f'  -> {out_path}\n     {total_cyl} cylinders ({fs_str}, ss={tpl.ss}, spt={tpl.spt}, hd={tpl.heads}), '
          f'{(4096 + datasize) / 1048576:.2f} MB, {used}/{ncl} clusters used ({(ncl - used) * cs // 1024} KB free)')


# ------------------------------------------------------------------ the games
BOOT_KERNEL = {'IO.SYS', 'MSDOS.SYS', 'IPL.SYS', 'BNBEE.SYS'}   # floppy-only DOS 2.11


def disks(folder):
    fs = sorted(glob.glob(os.path.join(glob.escape(folder), '*.[Ff][Dd][Ii]')))
    return [(os.path.splitext(f)[0][-1].upper(), read_fdi(f)) for f in fs]


def base_root(tpl, config, autoexec, batkey=False):
    root = Node('')
    for f in tpl.sysfiles:
        root.add(Node(f['path'], f['entry'], f['data']))
    if batkey and tpl.batkey:
        root.add(Node('BATKEY.COM', tpl.batkey['entry'], tpl.batkey['data']))
    root.add(text_file('CONFIG.SYS', config))
    root.add(text_file('AUTOEXEC.BAT', autoexec))
    return root


def game_file(f):
    return Node(f['path'], f['entry'], f['data'])


def nooch1(tpl, folder):
    root = base_root(tpl,
        'DEVICE=A:\\HIMEM.SYS\nDOS=HIGH,UMB\nFILES=20\nBUFFERS=20\n',
        '@ECHO OFF\nCD \\NOOCH\nPDT_DISP BON\nNA -o25 -f6\nNOOCH AAAAA\nCD \\\n')
    g = root.mkdir('NOOCH')
    orig = None
    for letter, files in disks(folder):
        for f in files:
            n = f['path'].upper()
            if n in BOOT_KERNEL:
                continue
            if n.startswith('PANIC'):
                if orig is None:
                    orig = g.mkdir('ORIG')
                orig.mkdir('DISK_' + letter).add(game_file(f))
                if letter != 'B':
                    continue
            g.add(game_file(f))
    return root


def nooch2(tpl, folder):
    root = base_root(tpl,
        'DEVICE=A:\\HIMEM.SYS\nDOS=HIGH,UMB\nFILES=20\nBUFFERS=25\n',
        '@ECHO OFF\nNC2\n')
    root.add(text_file('NC2.BAT',
        'Echo off\nCd \\NOOCH2\nBondisp.exe\nNa -o25 -f6\nNooch2.Exe\nNa -r\nCd \\\n'))
    g = root.mkdir('NOOCH2')
    seen = {}
    for letter, files in disks(folder):
        for f in files:
            n = f['path'].upper()
            if n in BOOT_KERNEL:
                continue
            prev = seen.get(n)
            if prev and prev[1]['data'] != f['data']:
                g.mkdir('ORIG').mkdir('DISK_' + prev[0]).add(game_file(prev[1]))
            seen[n] = (letter, f)
            g.add(game_file(f))
    return root


def nooch3(tpl, folder):
    menu = ('@ECHO OFF\nECHO \x1b*\nECHO \x1b[9;1H\n'
            'ECHO  [1] Nooch 3 MIDI (SC-55)\nECHO  [2] Nooch 3 FM\nECHO  [3] DOS\n'
            'A:\\BATKEY 0\n'
            'IF ERRORLEVEL 3 GOTO DOS\nIF ERRORLEVEL 2 GOTO FM\nIF ERRORLEVEL 1 GOTO MIDI\n'
            ':MIDI\nCD \\NOOCH3\nNC3MIDI\n'
            ':FM\nCD \\NOOCH3\nNOOCH3\n'
            ':DOS\nECHO \x1b*\n')
    if not tpl.batkey:
        menu = '@ECHO OFF\nCD \\NOOCH3\nNOOCH3\n'
    root = base_root(tpl,
        'DEVICE=A:\\HIMEM.SYS\nDOS=HIGH,UMB\nFILES=30\nBUFFERS=15\n', menu, batkey=True)
    g = root.mkdir('NOOCH3')
    for letter, files in disks(folder):
        d = g.mkdir(letter)
        for f in files:
            if f['path'].upper() in BOOT_KERNEL:
                continue
            d.add(game_file(f))
            if letter == 'B' and f['path'].upper().endswith('.BAT'):
                g.add(game_file(f))
    g.children.sort(key=lambda c: (c.is_dir, ))
    return root


GAMES = [
    ('Nooch1.*', nooch1, 'Nooch 1.hdi', 'NOOCH1'),
    ('Nooch2.*', nooch2, 'Nooch 2.hdi', 'NOOCH2'),
    ('Nooch3.*', nooch3, 'Nooch 3.hdi', 'NOOCH3'),
]


def main():
    tpath = sys.argv[1] if len(sys.argv) > 1 else (DEFAULT_TEMPLATE[0] if DEFAULT_TEMPLATE else None)
    if not tpath:
        sys.exit('template HDI not found; pass one on the command line')
    print('template:', tpath)
    tpl = Template(tpath)
    for pat, fn, outname, label in GAMES:
        folders = [p for p in glob.glob(os.path.join(HERE, pat)) if os.path.isdir(p)]
        if not folders:
            print('skip', pat); continue
        folder = folders[0]
        print(os.path.basename(folder))
        build_hdi(tpl, fn(tpl, folder), os.path.join(folder, outname), label)


if __name__ == '__main__':
    main()
