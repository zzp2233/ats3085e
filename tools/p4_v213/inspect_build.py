"""Read-only L29 map, symbol, command and disassembly checks."""
import json
import re
import subprocess
import sys
from pathlib import Path
from elftools.elf.elffile import ELFFile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'tools/p4_v212'))
from build import APP, SDK
from audit import audit, sha


def inspect(client, daily):
    audit(daily, False)
    z = client/'zephyr'
    elf = z/'zephyr.elf'
    assert not (client/'_firmware').exists()
    print('client ARM SHA256', sha(elf))
    cfg = (z/'.config').read_text(encoding='utf8')
    cache = (client/'CMakeCache.txt').read_text(encoding='utf8')
    assert 'P4_ATS_TLS:BOOL=ON' in cache
    for key in ('TLS','TCP','SPI','PIPE'):
        assert 'P4_'+key+'_BENCH:BOOL=OFF' in cache
    for flag in ('P4_W52_TRIM','EPD_W52_READER','SE','STACK_SENTINEL','THREAD_STACK_INFO','INIT_STACKS'):
        assert 'CONFIG_'+flag+'=y' in cfg
    for flag in ('FS_FATFS_MOUNT_MKFS','FS_FATFS_MKFS','P4_TLS_BENCH'):
        assert 'CONFIG_'+flag+'=y' not in cfg
    assert 'CONFIG_PSRAM_SIZE=0' in cfg
    assert not (client/'src/main/p4_local_key.h').exists()
    with elf.open('rb') as f:
        e = ELFFile(f)
        assert e['e_machine'] == 'EM_ARM'
        symbols = {s.name:(s['st_value'],s['st_size']) for s in e.get_section_by_name('.symtab').iter_symbols()
                   if s['st_value'] and s['st_size']}
    assert b'offline.invalid' not in elf.read_bytes()
    assert symbols['heap_base'][1] == 98304
    assert symbols['arena'][1] == 49160 and symbols['put_stack'][1] == 10240
    for symbol in ('p4_local_key','mbedtls_ssl_handshake_server_step','mbedtls_ssl_session_save',
                   'mbedtls_ssl_session_load','mbedtls_ssl_cache_init','p208_session'):
        assert symbol not in symbols
    for symbol in ('p4_tls_request p4_tls_release p4_l25_transport probe25 send25 recv25 '
                   'p4_upload_run p4_spi_request request_error put_spec part_read '
                   'mbedtls_ssl_get_session mbedtls_ssl_set_session mbedtls_ssl_handshake '
                   'mbedtls_ssl_write mbedtls_ssl_read mbedtls_x509_crt_verify_restartable '
                   'p4_tls_seed se_trng_process p208_ctr aes_cypher '
                   'heap_base put_stack arena batch job link25 blocks counters').split():
        print('symbol',symbol,'%08x %d'%symbols[symbol])
    m = (z/'zephyr.map').read_text(encoding='utf8', errors='replace')
    for region,name in [('FLASH','_flash_used'),('SRAM','_image_ram_end'),('SHARE_RAM','__share_ram_end')]:
        start,cap = (int(v,16) for v in re.search(r'^'+region+r'\s+(0x\w+)\s+(0x\w+)',m,re.M).groups())
        end = int(re.search(r'^\s+(0x\w+)\s+'+name+r' = ',m,re.M).group(1),16)
        used = end if region=='FLASH' else end-start
        assert 0 < used <= cap
        if region=='SRAM':
            assert cap-used >= 8192
        if region=='SHARE_RAM':
            assert used == 20948
        print('client',region,'used',used,'capacity',cap,'free',cap-used)
    commands = {Path(r['file']).resolve():r['command'] for r in
                json.loads((client/'compile_commands.json').read_text(encoding='utf8'))}
    lib = SDK/'thirdparty/crypto/mbedtls/mbedtls/library'
    src = APP/'src/main/p4_tls'
    assert not any(p.name in ('ssl_srv.c','ssl_cache.c','x509write_crt.c') for p in commands)
    for p in [*sorted(src.glob('*.c')),lib/'ssl_tls.c',lib/'ssl_cli.c',lib/'ssl_msg.c',lib/'gcm.c',
              SDK/'zephyr/drivers/se/aes.c', APP/'src/main/p4_upload.c']:
        assert '-DP4_ATS_TLS=1' in commands[p] and p.stat().st_mtime <= elf.stat().st_mtime
        if p.parent in (src,lib):
            assert 'tls_config.h' in commands[p]
        print('compiled',p.relative_to(ROOT).as_posix(),sha(p))
    for name,calls in [('run_worker',['z_impl_k_thread_create','z_impl_k_thread_join']),
                       ('put_worker',['p4_make_put','p4_build_put','mbedtls_ssl_conf_verify',
                                      'mbedtls_ssl_set_hostname','mbedtls_ssl_set_session',
                                      'mbedtls_ssl_handshake','mbedtls_ssl_get_verify_result',
                                      'p4_parse_reply','disconnect']),
                       ('disconnect',['mbedtls_ssl_close_notify','mbedtls_ssl_get_session','mbedtls_ssl_free']),
                       ('discard',['mbedtls_ssl_session_free','mbedtls_memory_buffer_alloc_free']),
                       ('p208_ctr',['aes_cypher'])]:
        asm = subprocess.check_output(['arm-none-eabi-objdump','-d','--disassemble='+name,elf], text=True)
        for fn in calls:
            assert '<'+fn+'>' in asm, (name,fn)
        print('calls',name,*calls)
    print('PASS build isolation, session APIs, memory gates')


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('assertions required')
    inspect(*(Path(p).resolve() for p in sys.argv[1:]))
