"""V217 offline release checks. Never opens a serial port or a network socket."""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import ssl
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
UMA = Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644')
ARCHIVE = Path('artifacts/board_test/V2/P4_V2_0/V2.0.17')
OUT = ROOT/ARCHIVE/'real'
BUILD = ROOT/'.local/t217/rc/w52'
PEER = UMA/'.local/v217/live'
AUDIO = ROOT/'.local/p4_large_20261203/p4large35.m4a'
ID = '20261228172107'
TAG = 'P4_V2_0_V2.0.17_DIAG_'
FW = OUT/(TAG+'ATS3085E_W52_LIVE_KEEP_NOR.fw')
ZIP = UMA/ARCHIVE/'live'/(TAG+'UMA503_R10_LIVE_APP_ONLY.zip')
CERT = ROOT/'artifacts/p3_sheca_20261123'
HOST = 'life-card-prod.eos-chongqing-1.cmecloud.cn'
sys.path[:0] = [str(ROOT/'.local/epd_testlib'), str(HERE.parent/'p4_v207'), str(HERE.parent)]
from p4_prepare_recording import manifest
from p4_v214.packages import validate, verify_atf
from verify import package, commands, APP, BOARD, ELFFile


def digest(f):
    return hashlib.sha256(f.read_bytes()).hexdigest()


def report(f):
    print(digest(f), f.stat().st_size, f)


def recording():
    assert digest(AUDIO) == '60312131e2e89128a77e03aa2b19e2a3f6f4144fe48be57a3320304595de2631'
    dst = OUT/'p4217.jsn'
    data = manifest(AUDIO, ID, 181376, '2026-12-03T09:56:11Z', 4096)
    assert data['fileSize'] == 3393986
    for name in [AUDIO.with_suffix('.jsn'), *(OUT.parents[1]/'V2.0.5').glob('p4201?.jsn')]:
        old = json.loads(name.read_bytes())
        assert old['localFileId'] != ID and dict(old, localFileId=ID) == data
    paths = subprocess.check_output(['rg','--files','-0','--hidden','--no-ignore',
                                     '-g','!.git','--iglob','*.jsn','--iglob','*.json'],cwd=ROOT)
    ids, seen, hits = set(), 0, 0
    for row in paths.decode('utf8').split('\0'):
        if not row or ROOT/row == dst:
            continue
        seen += 1
        buf = (ROOT/row).read_bytes().replace(b'\x00', b'')
        found = re.findall(rb'"localFileId"\s*:\s*"?([0-9]{14})', buf)
        if found:
            hits += 1
            ids.update(found)
        assert ID.encode() not in buf
    assert hits and ID.encode() not in ids
    print('PASS history',seen,'json/jsn files',hits,'with ID',len(ids),'distinct IDs')
    if not dst.exists():
        with dst.open('x', encoding='ascii') as f:
            f.write(json.dumps(data,separators=(',',':'))+'\n')
    assert json.loads(dst.read_bytes()) == data
    print('PASS new localFileId',ID)
    report(dst)
    report(AUDIO)


def trust():
    for path in ('p4_v209/wire.h','p4_v216/wire.h','p4_v217/wire.h','p4_v217/live217.h'):
        assert (ROOT/'tools'/path).read_bytes() == (UMA/'tools'/path).read_bytes()
        report(ROOT/'tools'/path)
    assert digest(HERE/'live217.h') == '87dafd3cdbfd2460c513901da36aacf2fd2204389643fc53352d6c41b6811c69'
    root = CERT/'object_root.der'
    txt = (UMA/'startup/app_release/demo/spi_link_https_uca_ca.h').read_text('utf8')
    text = txt.split('spi_https_uca_root[] = {')[1].split('}')[0]
    assert root.read_bytes() == bytes(int(v,16) for v in re.findall(r'0x([a-fA-F\d]{2})',text))
    report(root)
    exe = 'C:/Actions/ZEPHYR_SDK/1.10/Git/mingw64/bin/openssl.exe'
    with tempfile.TemporaryDirectory(dir=ROOT/'.local/t217') as tmp:
        for src,out in zip(('object_root','sheca_ov_server_ca_g5','object_leaf'),('root','mid','leaf')):
            (Path(tmp)/(out+'.pem')).write_text(ssl.DER_cert_to_PEM_cert((CERT/(src+'.der')).read_bytes()))
        def verify(host, at):
            return subprocess.run([exe,'verify','-CAfile','root.pem','-no-CApath','-untrusted','mid.pem',
                    '-purpose','sslserver','-verify_hostname',host,'-attime',str(at),'leaf.pem'],
                    cwd=tmp,capture_output=True).returncode
        assert not verify(HOST,1798452951)
        assert verify('invalid.example',1798452951) and verify(HOST,1801440000)
        print(subprocess.check_output([exe,'x509','-in','leaf.pem','-noout','-dates'],cwd=tmp).decode().strip())
        print('PASS archived chain and hostname at 1798452951, wrong host and expired rejected')


def audit():
    trust()
    z = BUILD/'zephyr'
    cache = (BUILD/'CMakeCache.txt').read_text('utf8')
    for name in ('V217_LIVE','V217','ATS_TLS','W52_TRIM','READER','LOCAL_UPLOAD'):
        assert 'P4_'+name+':BOOL=ON' in cache
    assert 'P4_V216:BOOL=OFF' in cache and 'P4_R14_DIAG:BOOL=OFF' in cache
    assert (BUILD/'src/main/p4_local_key.h').is_file()
    with (z/'zephyr.elf').open('rb') as f:
        e = ELFFile(f)
        symbols = {s.name:s for s in e.get_section_by_name('.symtab').iter_symbols() if s['st_value']}
        commands(e,symbols)
        for name in ('p4_v217_upload','p4_v217_select','p4_v217_allowed','p4_v217_profile',
                     'p4_spi_request','p4_upload_run','p4_local_key','p217_root_der','utc217',
                     'p4_tls_request','p4_v216_transport','p4_v217_exchange','spi_acts_spi2_circular_transfer'):
            assert name in symbols, name
        assert symbols['p4_v217_profile']['st_info']['bind'] == 'STB_GLOBAL'
        assert not {'p4_fixture_key','p4_spi_test_request'} & symbols.keys()
    b = (z/'zephyr.bin').read_bytes()
    assert b.count((CERT/'object_root.der').read_bytes()) == 1
    assert HOST.encode()+b'\0' in b and b'--ats-tls\0' in b
    assert all(token not in b for token in (b'offline.invalid',b'other.invalid',b'imei_suffix=',
                b'X-Amz-Signature=',b'PRIVATE KEY-----',b'Bearer ',b'127.0.0.1'))
    for name in ('zephyr.elf','zephyr.bin','.config'):
        report(z/name)
    print('PASS W52 live profile, legacy default and physical SPI2 linked')
    for row in (PEER/'inputs.sha256').read_text('utf8').splitlines():
        h,p = row.split('  ')
        assert digest(UMA/p) == h,p
    for f in (PEER/'inputs.sha256',PEER/'image/app.elf',PEER/'image/app.bin', ZIP):
        report(f)
    assert validate(ZIP.read_bytes(),'90ec9377ff1df2c7bf7c8dabcbcd66fde641c39f72812ad408bc2c6425dbfa2b') == (PEER/'image/app.bin').read_bytes()
    assert digest(ZIP.parent/(TAG+'UMA503_R10_LIVE.elf')) == digest(PEER/'image/app.elf')
    assert digest(ZIP)+'  '+ZIP.name in (ZIP.parent/'SHA256SUMS.txt').read_text('utf8').splitlines()
    print('PASS UMA V7 APP_ONLY and app.bin')


def build():
    trust()
    BUILD.parent.mkdir(parents=True,exist_ok=True)
    runpy.run_path(str(HERE/'build.py'))['compile_profile'](BUILD,'live')


def pack():
    audit()
    assert not FW.exists() and not (BUILD/'_firmware').exists()
    os.chdir(ROOT/'TAG_ZS3085E_241230/zephyr')
    runpy.run_path('build.py')['build_firmware'](BOARD,str(BUILD),str(Path.cwd()/'boards/arm'/BOARD),
                                               str(APP),str(APP/'boards'/BOARD))


def release():
    audit()
    package(BUILD)
    src, = (BUILD/'_firmware').glob('*.fw')
    raw = src.read_bytes()
    verify_atf(raw)
    if not FW.exists():
        with FW.open('xb') as f:
            f.write(raw)
    assert list(OUT.rglob('*.fw')) == [FW] and FW.read_bytes() == raw
    report(FW)


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('Assertions required')
    {'recording':recording,'trust':trust,'build':build,'audit':audit,'pack':pack,'release':release}[sys.argv[1]]()
