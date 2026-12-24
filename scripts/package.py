"""Build the single-file Windows distribution. Downloads occur only at build time."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / 'build'
OUT = ROOT / 'dist'
CACHE = WORK / 'downloads'
STAGE = WORK / 'payload'
CSC = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
LOCK = json.loads((ROOT / 'network/dependencies.json').read_text(encoding='utf-8'))
PLAYER = 'SoundCloudPlayer.exe'
EXE = 'SoundCloudRPC.exe'
SOURCES = 'Network-Sources.zip'
DIRECT = ('winws2.exe', 'zapret-lib.lua', 'zapret-antidpi.lua', 'tls-google3.bin')


def digest(data):
    return hashlib.sha256(data).hexdigest().upper()


def verified(name, data, expected):
    if digest(data) != expected:
        raise ValueError(f'Unexpected SHA-256 for {name}. Check the upstream release before rebuilding.')
    return data


def dependency(name, group='downloads'):
    """An existing cache entry must pass the exact same check as fresh data."""
    url, expected = LOCK[group][name]
    dest = CACHE / name
    if dest.exists():
        verified(name, dest.read_bytes(), expected)
        return dest
    print('Fetching', name, flush=True)
    if not url.startswith('https://') or Path(name).name != name:
        raise ValueError('Invalid download manifest entry')
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'SoundCloudRPC-build/0.2'})
            with urllib.request.urlopen(req, timeout=65) as resp:
                if not resp.url.startswith('https://'):
                    raise ValueError('Insecure redirect')
                data = resp.read(32 * 1024 * 1024)
            break
        except OSError:
            if attempt == 3:
                raise
            time.sleep(1 + 2 * attempt)
    verified(name, data, expected)
    tmp = dest.with_suffix(dest.suffix + '.part')
    tmp.write_bytes(data)
    tmp.replace(dest)
    return dest


def prepare():
    for directory in (CACHE, STAGE, OUT):
        directory.mkdir(exist_ok=True, parents=True)
    for name in DIRECT:
        (STAGE / name).write_bytes(dependency(name).read_bytes())
    with zipfile.ZipFile(dependency('WinDivert-2.2.2-A.zip')) as archive:
        for name in ['WinDivert.dll', 'WinDivert64.sys']:
            data = archive.read('WinDivert-2.2.2-A/x64/' + name)
            (STAGE / name).write_bytes(verified(name, data, LOCK['libraries'][name]))
    with tarfile.open(dependency('cygwin-3.6.12-1-x86_64.tar.xz'), mode='r:xz') as archive:
        data = archive.extractfile('usr/bin/cygwin1.dll').read()
        name = 'cygwin1.dll'
        (STAGE / name).write_bytes(verified(name, data, LOCK['libraries'][name]))
    with zipfile.ZipFile(OUT / SOURCES, 'w', zipfile.ZIP_STORED) as archive:
        for name in LOCK['source']:
            archive.write(dependency(name, 'source'), name)
        for item in sorted((ROOT / 'licenses').glob('*.txt')):
            archive.write(item, 'licenses/' + item.name)
        for file in ('network/dependencies.json', 'docs/NETWORK.md', 'LICENSE'):
            archive.write(ROOT / file, file)
    notices = [(ROOT / 'LICENSE').read_text(encoding='utf-8'),
               (ROOT / 'THIRD_PARTY_NOTICES.txt').read_text(encoding='utf-8')]
    for item in sorted((ROOT / 'licenses').glob('*.txt')):
        notices.append(item.name + '\n\n' + item.read_text(encoding='utf-8'))
    (STAGE / 'Notices.txt').write_text('\n\n'.join(notices), encoding='utf-8')


def build_player():
    args = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--log-level', 'WARN',
            '--onefile', '--windowed', '--noupx', '--name', Path(PLAYER).stem, '--icon', str(ROOT / 'assets/app.ico'),
            '--specpath', str(WORK), '--workpath', str(WORK / 'player'), '--distpath', str(STAGE)]
    for item, dest in [('assets/app.ico', 'assets'), ('assets/fonts', 'assets/fonts'),
                       ('reader.js', '.'), ('app_config.json', '.'), ('THIRD_PARTY_NOTICES.txt', '.')]:
        args.extend(['--add-data', str(ROOT / item) + ';' + dest])
    subprocess.run([*args, str(ROOT / 'app.py')], cwd=ROOT, check=True)


def compile_host(checks=False):
    exe = WORK / 'NetworkChecks.exe' if checks else OUT / EXE
    args = [str(CSC), '/nologo', '/optimize+', '/warnaserror+', '/codepage:65001', '/platform:x64',
            '/r:System.Management.dll', '/r:System.Windows.Forms.dll', '/r:System.Drawing.dll',
            '/r:System.Web.Extensions.dll', '/out:' + str(exe), '/win32icon:' + str(ROOT / 'assets/app.ico')]
    if checks:
        args.extend(['/target:exe', '/define:CHECK_BUNDLE', '/main:SoundCloudDirect.NetworkChecks',
                     str(ROOT / 'tests/NetworkChecks.cs')])
    else:
        args.extend(['/target:winexe', '/win32manifest:' + str(ROOT / 'network/app.manifest')])
    names = [PLAYER, 'Notices.txt', *DIRECT, *LOCK['libraries']]
    lines = []
    for name in names:
        file = STAGE / name
        lines.append(name + ' ' + digest(file.read_bytes()))
        args.append('/res:' + str(file) + ',payload.' + name)
    (WORK / 'files.sha256').write_text('\n'.join(lines) + '\n', encoding='ascii')
    args.append('/res:' + str(WORK / 'files.sha256') + ',files.sha256')
    args.extend(str(f) for f in sorted((ROOT / 'network').glob('*.cs')))
    subprocess.run(args, cwd=ROOT, check=True)
    return exe


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--host-only', action='store_true',
                    help='Local iteration with a previously built player and dependencies')
    args = ap.parse_args()
    if not args.host_only:
        prepare()
        build_player()
    test = compile_host(checks=True)
    result = subprocess.check_output([str(test)], text=True, timeout=35, cwd=ROOT).strip()
    port, pac = result.split()
    subprocess.run(['node', 'tests/check-pac.cjs', port, pac], cwd=ROOT, check=True)
    host = compile_host()
    subprocess.run([str(host), '--check'], check=True, timeout=45, cwd=ROOT)
    sums = [digest((OUT / f).read_bytes()).lower() + '  ' + f for f in (EXE, SOURCES)]
    (OUT / 'SHA256SUMS.txt').write_text('\n'.join(sums) + '\n', encoding='ascii', newline='\n')
    print('Built and checked ' + str(host), *sums, sep='\n')


if __name__ == '__main__':
    main()
