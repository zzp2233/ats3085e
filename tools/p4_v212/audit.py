"""Audit a pair of existing L28 / W52 builds without rewriting either."""
import csv
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from elftools.elf.elffile import ELFFile
from build import APP, ROOT, SDK


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_history():
    base = ROOT/'artifacts/board_test/V2/P4_V2_0/V2.0.9/logs/L25_05'
    path = base/'cases.csv'
    assert sha(path) == 'c93f961f5b654e3d4d91f32426f713161dfaf3063512bb5d89b14519b2e951ba'
    with path.open(encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 59
    for r in rows:
        for field in ('CASE_r', 'CASE_g', 'RESULT_state', 'CASE_name'):
            assert r['A_'+field] == r['U_'+field]
        assert r['A_CASE_r'] == '2547998185'
    assert sum(r['A_RESULT_state'] == '0' for r in rows) == 35
    assert sum(r['A_RESULT_state'] == '1' for r in rows) == 24
    selected = [r for r in rows if r['name'].startswith('edge') or r['name'] in ('spiUp', 'spiDown')]
    assert len(selected) == 26
    for r in selected:
        assert r['A_RESULT_state'] == '0'
        assert r['A_FLOW_take'] == r['U_FLOW_take'] == r['up']
        assert r['A_FLOW_down'] == r['U_FLOW_down'] == r['down']
        assert r['A_FLOW_crc'] == r['U_FLOW_crc']
        assert r['A_ACCOUNT_downcrc'] == r['U_STAT_downcrc']
    p = rows[0]
    assert p['name'] == 'probe' and p['U_RESULT_rc'] == '-111' and p['U_DIAL_ce'] == '115'
    assert sha(ROOT/'tools/p4_v209/wire.h') == '9577cffb5fcf17e32a4c0d7c928ab728284c92deda292043db0e7c460bea512f'
    print('L25_05 archived CSV matched 35 pass / 24 skip, 24 edges and two full SPI directions, probe -111')


def audit(path, active):
    path = path.resolve()
    z = path/'zephyr'
    elf = z/'zephyr.elf'
    assert not (path/'_firmware').exists()
    with elf.open('rb') as f:
        e = ELFFile(f)
        assert e['e_machine'] == 'EM_ARM'
        syms = {s.name: (s['st_value'], s['st_size']) for s in e.get_section_by_name('.symtab').iter_symbols()
                if s['st_value'] and s['st_size']}
    print(path.name, 'ARM SHA256', sha(elf))
    cfg = (z/'.config').read_text(encoding='utf-8')
    cache = (path/'CMakeCache.txt').read_text(encoding='utf-8')
    for key in ('P4_W52_TRIM', 'EPD_W52_READER', 'STACK_SENTINEL', 'THREAD_STACK_INFO', 'INIT_STACKS'):
        assert 'CONFIG_'+key+'=y' in cfg
    for key in ('TLS', 'TCP', 'SPI', 'PIPE'):
        assert 'P4_'+key+'_BENCH:BOOL=OFF' in cache
    assert ('P4_ATS_TLS:BOOL='+('ON' if active else 'OFF')) in cache
    assert 'CONFIG_PSRAM_SIZE=0' in cfg
    assert syms['heap_base'][1] == 98304
    assert 'p4_spi_request' in syms and 'p4_upload_run' in syms
    assert ('p4_tls_request' in syms) == active
    assert ('p4_local_key' in syms) != active
    m = (z/'zephyr.map').read_text(encoding='utf-8', errors='replace')
    for region, name in [('FLASH', '_flash_used'), ('SRAM', '_image_ram_end'), ('SHARE_RAM', '__share_ram_end')]:
        start, cap = map(lambda x: int(x, 16), re.search(
            r'^'+region+r'\s+(0x\w+)\s+(0x\w+)', m, re.M).groups())
        end = int(re.search(r'^\s+(0x\w+)\s+'+name+r' = ', m, re.M).group(1), 16)
        used = end if region == 'FLASH' else end-start
        assert 0 < used <= cap
        if region == 'SRAM':
            assert cap-used >= 8192
        print(path.name, region, 'used', used, 'capacity', cap, 'free', cap-used)
    commands = {Path(r['file']).resolve():r['command'] for r in
                json.loads((path/'compile_commands.json').read_text(encoding='utf-8'))}
    src = APP/'src/main/p4_tls'
    files = sorted(src.glob('*.c'))
    assert len(files) == 4 and all((p in commands) == active for p in files)
    if not active:
        assert not any(n.startswith('mbedtls_ssl_') for n in syms)
        return
    assert not (path/'src/main/p4_local_key.h').exists()
    assert 'CONFIG_SE=y' in cfg and 'CONFIG_FS_FATFS_MOUNT_MKFS=y' not in cfg
    assert 'CONFIG_FS_FATFS_MKFS=y' not in cfg and 'CONFIG_P4_TLS_BENCH=y' not in cfg
    lib = SDK/'thirdparty/crypto/mbedtls/mbedtls/library'
    assert not any(p.name in ('ssl_srv.c', 'ssl_cache.c', 'x509write_crt.c') for p in commands)
    for p in files + [lib/'ssl_cli.c', lib/'ssl_msg.c', lib/'ssl_tls.c', lib/'gcm.c',
                      SDK/'zephyr/drivers/se/aes.c', APP/'src/main/p4_upload.c']:
        assert '-DP4_ATS_TLS=1' in commands[p]
        assert p.stat().st_mtime <= elf.stat().st_mtime
        if p.parent == lib or p.parent == src:
            assert 'tls_config.h' in commands[p]
        print('compiled', p.relative_to(ROOT).as_posix(), sha(p))
    assert b'offline.invalid' not in elf.read_bytes()
    assert not any(n in syms for n in ('p208_session', 'p208_ready', 'mbedtls_ssl_handshake_server_step',
                                       'mbedtls_ssl_set_session', 'mbedtls_ssl_cache_init'))
    names = ('p4_tls_request put_worker p4_make_put p4_parse_reply p4_l25_transport send25 recv25 step '
             'put_spec part_read request_error p4_spi_request p4_upload_run p4_tls_seed se_trng_process '
             'mbedtls_ssl_set_bio mbedtls_ssl_handshake mbedtls_ssl_set_hostname mbedtls_ssl_get_verify_result '
             'mbedtls_x509_crt_verify_restartable mbedtls_ssl_write mbedtls_ssl_read mbedtls_ssl_close_notify '
             'mbedtls_ssl_free mbedtls_platform_gmtime_r gmtime_r p208_ctr aes_cypher '
             'heap_base arena job link25 blocks counters put_stack').split()
    for name in names:
        print('symbol', name, '%08x %d' % syms[name])
    for name, calls in [('p4_tls_request', ['z_impl_k_thread_create', 'z_impl_k_thread_join']),
                        ('put_worker', ['p4_make_put', 'mbedtls_ssl_set_bio', 'mbedtls_ssl_set_hostname',
                                        'mbedtls_ssl_handshake', 'mbedtls_ssl_get_verify_result',
                                        'mbedtls_ssl_read', 'mbedtls_ssl_close_notify', 'mbedtls_ssl_free']),
                        ('p208_ctr', ['aes_cypher'])]:
        asm = subprocess.check_output(['arm-none-eabi-objdump', '-d', '--disassemble='+name, elf], text=True)
        for fn in calls:
            assert '<'+fn+'>' in asm
        print('calls', name, *calls)


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('assertions required')
    check_history()
    audit(Path(sys.argv[1]), True)
    audit(Path(sys.argv[2]), False)
    print('PASS ARM reachability, RAM gate, legacy isolation')
