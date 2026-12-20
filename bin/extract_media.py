#!/usr/bin/env python3
"""Extrai todos os .rpa (Ren'Py) e .pck (Godot) de UM jogo e mantem so imagem/video.
Uso: extract_media.py <pasta_do_jogo> <pasta_de_saida>
Saida: <saida>/game (estrutura original) e <saida>/all (tudo junto, plano)."""
import sys, os, io, re, zlib, pickle, shutil, struct

MEDIA = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.avif',
         '.webm', '.mp4', '.mkv', '.avi', '.ogv', '.mov', '.mpg', '.mpeg', '.m4v', '.flv'}

class Safe(pickle.Unpickler):
    def find_class(self, module, name):
        raise pickle.UnpicklingError(f"blocked {module}.{name}")

def is_media(name):
    return os.path.splitext(name)[1].lower() in MEDIA

def save(game_out, rel, data_or_path):
    dest = os.path.normpath(os.path.join(game_out, rel))
    if not dest.startswith(game_out + os.sep):
        return False
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if isinstance(data_or_path, bytes):
        with open(dest, 'wb') as o: o.write(data_or_path)
    else:
        shutil.copy2(data_or_path, dest)
    return True

def read_rpa(path, game_out):
    n = 0
    with open(path, 'rb') as f:
        h = f.readline().split()
        if not h or h[0] not in (b'RPA-3.0', b'RPA-3.2'):
            print(f"  ! formato nao suportado: {path}"); return 0
        key = 0
        for k in h[2:]: key ^= int(k, 16)
        f.seek(int(h[1], 16))
        index = Safe(io.BytesIO(zlib.decompress(f.read()))).load()
        for name, entries in index.items():
            if isinstance(name, bytes): name = name.decode('utf-8', 'replace')
            if not is_media(name): continue
            data = b''
            for e in entries:
                off, length = e[0] ^ key, e[1] ^ key
                prefix = e[2] if len(e) > 2 else b''
                if isinstance(prefix, str): prefix = prefix.encode('latin1')
                f.seek(off)
                data += prefix + f.read(length - len(prefix))
            n += save(game_out, name, data)
    return n

def read_pck(path, game_out):
    """Godot .pck (formatos 1-3). Texturas .ctex (webp/png) viram arquivos de imagem."""
    n = 0
    with open(path, 'rb') as f:
        if f.read(4) != b'GDPC':
            print(f"  ! pck invalido: {path}"); return 0
        fmt = struct.unpack('<I', f.read(4))[0]
        if fmt > 3:
            print(f"  ! pck formato {fmt} nao suportado: {path}"); return 0
        f.read(12)                                   # versao da engine
        flags, base, diroff = 0, 0, 0
        if fmt >= 2:
            flags = struct.unpack('<I', f.read(4))[0]
            base, diroff = struct.unpack('<QQ', f.read(16))
            if flags & 1:
                print(f"  ! pck com diretorio criptografado: {path}"); return 0
            f.seek(diroff)
        else:
            f.read(64)
        count = struct.unpack('<I', f.read(4))[0]
        files = {}
        for _ in range(count):
            ln = struct.unpack('<I', f.read(4))[0]
            name = f.read(ln).rstrip(b'\0').decode('utf-8', 'replace')
            off, size = struct.unpack('<QQ', f.read(16))
            f.read(16)                               # md5
            fl = struct.unpack('<I', f.read(4))[0] if fmt >= 2 else 0
            if name.startswith('res://'): name = name[6:]
            files[name] = (off + (base if fmt >= 2 else 0), size, fl)

        def get(name):
            off, size, _ = files[name]
            f.seek(off); return f.read(size)

        # ctex -> caminho original, via arquivos .import
        src_of = {}
        for name in files:
            if name.endswith('.import'):
                txt = get(name).decode('utf-8', 'replace')
                p = re.search(r'^path="res://([^"]+\.ctex)"', txt, re.M)
                s = re.search(r'^source_file="res://([^"]+)"', txt, re.M)
                if p: src_of[p.group(1)] = s.group(1) if s else name[:-len('.import')]

        for name, (off, size, fl) in files.items():
            if fl & 1: continue                      # criptografado
            if name.endswith('.ctex'):
                d = get(name)
                if d[:4] != b'GST2' or len(d) < 56: continue
                kind = struct.unpack('<I', d[36:40])[0]
                if kind not in (1, 2): continue      # so png/webp embutido
                ext = '.png' if kind == 1 else '.webp'
                orig = src_of.get(name) or re.sub(r'^\.godot/imported/|-[0-9a-f]{32}\.ctex$', '', name)
                rel = os.path.splitext(orig)[0] + ext
                if os.path.exists(os.path.join(game_out, rel)):
                    rel = orig + ext                  # evita sobrescrever (a.png vs a.jpg)
                psz = struct.unpack('<I', d[52:56])[0]
                n += save(game_out, rel, d[56:56 + psz])
            elif is_media(name) and not name.startswith('.godot/'):
                n += save(game_out, name, get(name))
    return n

def build_all(game_out, all_out):
    n = 0
    for root, _, files in os.walk(game_out):
        for fn in files:
            rel = os.path.relpath(os.path.join(root, fn), game_out)
            flat = rel.replace(os.sep, '__')
            os.makedirs(all_out, exist_ok=True)
            shutil.copy2(os.path.join(root, fn), os.path.join(all_out, flat))
            n += 1
    return n

def main():
    if len(sys.argv) != 3:
        sys.exit("uso: extract_media.py <pasta_do_jogo> <pasta_de_saida>")
    src, out = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
    gdir = os.path.join(src, 'game')
    if not os.path.isdir(gdir):
        gdir = src                                # ex.: jogos Godot (game.pck na raiz)
    if os.path.exists(out) and os.listdir(out):
        sys.exit(f"{out} ja existe e nao esta vazia; apague ou escolha outra")
    game_out, all_out = os.path.join(out, 'game'), os.path.join(out, 'all')
    os.makedirs(game_out, exist_ok=True)
    total = 0
    for root, _, files in os.walk(gdir):          # soltos no jogo
        for fn in files:
            if is_media(fn):
                p = os.path.join(root, fn)
                total += save(game_out, os.path.relpath(p, gdir), p)
    for root, _, files in os.walk(gdir):          # dentro dos .rpa
        for fn in sorted(files):
            if fn.lower().endswith('.rpa'):
                total += read_rpa(os.path.join(root, fn), game_out)
            elif fn.lower().endswith('.pck'):
                total += read_pck(os.path.join(root, fn), game_out)
    copied = build_all(game_out, all_out)
    print(f"{total} midias em {game_out}, {copied} em {all_out}")

main()
