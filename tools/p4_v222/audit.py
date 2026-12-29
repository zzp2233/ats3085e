"""Read the actual linked ARM tables and resources. Local integration checks only."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import sys

from configure import APP, ROOT, OUT, inputs
sys.path[:0] = [str(ROOT/'.local/epd_testlib'), str(ROOT/'tools/p4_v217')]
from elftools.elf.elffile import ELFFile


def adfu(read, symbols, handler):
    """Run only the registered SDK reboot handler, stopping before PM entry."""
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_MCLASS, UC_MODE_THUMB, UC_HOOK_CODE
    from unicorn.arm_const import (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2,
                                   UC_ARM_REG_PC, UC_ARM_REG_LR, UC_ARM_REG_SP)
    cpu = Uc(UC_ARCH_ARM, UC_MODE_MCLASS | UC_MODE_THUMB)
    cpu.mem_map(0x10000000, 0x200000)
    cpu.mem_map(0x30000000, 0x1000)
    assert handler == symbols['shell_cmd_reboot']['st_value']
    start = handler & ~1
    cpu.mem_write(start, read(start, symbols['shell_cmd_reboot']['st_size']))
    arg = 0x30000000
    cpu.mem_write(arg, struct.pack('<II',arg+8,arg+15)+b'reboot\0adfu\0')
    cpu.reg_write(UC_ARM_REG_R1, 2)
    cpu.reg_write(UC_ARM_REG_R2, arg)
    cpu.reg_write(UC_ARM_REG_SP, arg+0xff8)
    seen = []

    def intercept(u, pc, size, name):
        if name == 'strcmp':
            assert bytes(u.mem_read(u.reg_read(UC_ARM_REG_R0), 5)) == b'adfu\0'
            assert read(u.reg_read(UC_ARM_REG_R1), 5) == b'adfu\0'
            u.reg_write(UC_ARM_REG_R0, 0)
        else:
            assert read(u.reg_read(UC_ARM_REG_R2), 12) == b'reboot adfu\n'
        seen.append(name)
        u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

    for name in ('strcmp', 'shell_fprintf'):
        pc = symbols[name]['st_value'] & ~1
        cpu.hook_add(UC_HOOK_CODE, intercept, name, begin=pc, end=pc)
    stop = symbols['sys_pm_reboot']['st_value'] & ~1
    cpu.emu_start(handler, stop, count=128)
    assert seen == ['strcmp', 'shell_fprintf']
    assert cpu.reg_read(UC_ARM_REG_PC) == stop and cpu.reg_read(UC_ARM_REG_R0) == 0x100


def tables(elf, symbols):
    def read(addr, n):
        elf.stream.seek(next(elf.address_offsets(addr, n)))
        return elf.stream.read(n)

    def commands(address, root=False):
        tag, ptr = struct.unpack('<II', read(address, 8))
        assert tag == 0
        entries = {}
        for i in range(128):
            name, _, sub, handler, argc, opt = struct.unpack('<4I2B2x', read(ptr+i*20, 20))
            if not name:
                return entries
            key = read(name, 40).split(b'\0')[0].decode()
            assert key not in entries
            entries[key] = (sub, handler, argc, opt)
            if root:
                return entries
        raise ValueError('unterminated shell table')

    result = {}
    roots = {}
    for offset in range(symbols['__shell_root_cmds_start']['st_value'],
                        symbols['__shell_root_cmds_end']['st_value'], 8):
        group = commands(offset, True)
        assert len(group) == 1 and not group.keys() & roots.keys()
        roots.update(group)
    result['roots'] = roots
    if 'dbg' in roots:
        table = roots['dbg'][0]
        dbg = commands(table)
        index = list(dbg).index('reboot')
        base, = struct.unpack('<I', read(table+4, 4))
        help_text, = struct.unpack('<I', read(base+index*20+4, 4))
        assert read(help_text, 14) == b'reboot [adfu]\0'
        adfu(read, symbols, dbg['reboot'][1])
    for name in ('app', 'epd'):
        root = commands(symbols['shell_cmd_'+name]['st_value'], True)
        result[name] = commands(root[name][0])
    for name in ('flow','reader','ui'):
        result[name] = commands(result['epd'][name][0])
    return result


def check_tables(t, symbols, restricted, live):
    def handler(group, name, function, required, optional=0):
        assert t[group][name] == (0, symbols[function]['st_value'], required, optional), name

    handler('app','p4uploadfile','shell_p4uploadfile',0)
    if live:
        handler('app','p4reconcile','shell_p4reconcile',3)
    if restricted:
        assert set(t['app']) == ({'p4uploadfile','p4reconcile'} if live else {'p4uploadfile'})
        assert not {'shell_acts_app_cmds', 'shell_p4local', 'cmd_reader_frames', 'cmd_wire',
                    'cmd_show', 'shell_spi2stress', 'shell_spi2put', 'shell_at2tx'} & symbols.keys()
    else:
        assert {'spi2stress', 'spi2put', 'p4local', 'spi2ram'} <= t['app'].keys()
    epd = {'init','status','pages','pdf','sleep','ui','reader','flow'}
    assert set(t['epd']) == (epd if restricted else epd | {'show','failnext','wireframe','probe'})
    for name, argc in [('pages',4), ('pdf',8)]:
        handler('epd',name,'cmd_pdf',argc)
    ui = {'shelf', 'move', 'select', 'redraw', 'standby'}
    assert t['ui'].keys() == ui
    for name in ui:
        handler('ui',name,'cmd_ui',1)
    flow = {'open','next','prev','chapter','size','back','resume','toc','mark','find',
            'hit','links','link','return','cover'}
    assert set(t['flow']) == (flow if restricted else flow | {'fault','stats'})
    for name in flow:
        argc = 2 if name in {'open','chapter','size','resume','hit','link'} else 1
        handler('flow',name,'cmd_flow',argc,int(name == 'find'))
    reader = {'txt','list','resume','open','next','prev','close','mode','status'}
    assert set(t['reader']) == (reader if restricted else reader | {'frames'})
    for name in reader:
        fn = name if name in {'open','mode','status'} else 'step'
        handler('reader',name,'cmd_reader_'+fn,2 if name in {'open','mode'} else 1)


def review(out, product=False):
    restricted, live = out.name != 'default', out.name == 'live'
    assert (out/'inputs.sha256').read_text('utf-8') == inputs(product), 'inputs changed after build'
    cache = (out/'CMakeCache.txt').read_text('utf-8').splitlines()
    assert 'CMAKE_HOME_DIRECTORY:INTERNAL='+APP.as_posix() in cache
    flags = {'V217':True, 'ATS_TLS':True, 'READER':True, 'W52_TRIM':True,
             'V217_LIVE':live, 'V220_RECOVERY':True, 'V222_RESTRICT_SHELL':restricted,
             'V218_MEASURE':False, 'V217_QUIET_TRACE':False, 'V219_COALESCE':False,
             'V219_COMPARE':False}
    for key, enabled in flags.items():
        assert 'P4_'+key+':BOOL='+('ON' if enabled else 'OFF') in cache, key
    cmds = {Path(x['file']).resolve():x['command'] for x in
            json.loads((out/'compile_commands.json').read_text('utf-8'))}
    for file in ('p4_upload.c','p4_checkpoint.c','system_app_shell.c','epd_se0390nqz02_shell.c'):
        cmd = cmds[APP/'src/main'/file]
        assert ('-DP4_V222_RESTRICT_SHELL=1' in cmd) == restricted
        assert '-DP4_V220_RECOVERY=1' in cmd
        for opt in ('V220_RESPONSE_LOSS','V219_DRAIN_FETCH'):
            assert '-DP4_'+opt+'=1' not in cmd
    z = out/'zephyr'
    config = set((z/'.config').read_text('utf-8').splitlines())
    stack = 4096 if restricted else 2048
    for entry in ('EPD_W52_READER=y','EPD_SE0368NQW52=y','EPD_SPI3_HZ=4000000',
                  'EPD_SPI3_COLUMNS=4','AUDIO=y','BT_BAS=y','USB_MASS_STORAGE=y',
                  'INIT_STACKS=y','THREAD_STACK_INFO=y','STACK_SENTINEL=y',
                  'SYS_WAKELOCK=y',f'SHELL_STACK_SIZE={stack}'):
        assert 'CONFIG_'+entry in config, entry
    assert not {'CONFIG_EPD_SPI3_DMA=y','CONFIG_FS_FATFS_MOUNT_MKFS=y'} & config
    path = z/'zephyr.elf'
    with path.open('rb') as f:
        elf = ELFFile(f)
        symbols = {s.name:s for s in elf.get_section_by_name('.symtab').iter_symbols() if s['st_value']}
        required = {'audio_record_create','bt_manager_init','epd_native_pdf','epd_reader_shutdown',
                    'epub_prepare','reader_utf8_next','p4_checkpoint_open','p4_checkpoint_save',
                    'p4_upload_run','p4_v217_upload','p4_tls_request','p4_spi_request',
                    'spi_acts_spi2_circular_transfer','spi_acts_epd_tx'}
        assert required <= symbols.keys(), required - symbols.keys()
        assert ('p4_local_key' in symbols) == live
        sizes = {'epd_txt_frame':52272,'image_block':396,'pdf_work':60000,
                 'gc_lut':245,'put_stack':10240,'shell_uart_stack':stack}
        for name, size in sizes.items():
            assert symbols[name]['st_size'] == size, name
        t = tables(elf, symbols)
        check_tables(t, symbols, restricted, live)
        if product:
            assert restricted and not live
            assert set(t['roots']) == {'amp','app','clear','epd','help','resize','shell'}
            assert 'CONFIG_BT_ANCS_AMS=y' in config
            assert 'CONFIG_SHELL_DBG=y' not in config
        else:
            assert 'dbg' in t['roots']
    if live:
        # Uses the SDK's existing profile selector and destination checks;
        # only those ARM functions execute, never the upload entry point.
        import policy
        policy.BUILD = out
        policy.verify()
    log = (out/'build.log').read_text('utf-8', errors='replace')
    memory = {}
    for region, used, capacity, unit in re.findall(
            r'^\s*(FLASH|SRAM|SHARE_RAM):\s+(\d+) B\s+(\d+) (B|KB)\s+', log, re.M):
        capacity = int(capacity)*(1024 if unit == 'KB' else 1)
        assert int(used) < capacity
        memory[region] = {'used':int(used), 'free':capacity-int(used)}
    assert len(memory) == 3
    return dict(scope='offline_linked_image', profile=out.name, memory=memory,
                elf=hashlib.sha256(path.read_bytes()).hexdigest(), sizes=sizes,
                commands={g:sorted(items) for g, items in t.items()},
                adfu='offline_handler_only' if 'dbg' in t['roots'] else 'unavailable',
                product_overlay=product, sources=hashlib.sha256(inputs(product).encode()).hexdigest())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profiles', nargs='+', choices=('model','live','default'))
    parser.add_argument('--out', type=Path, default=OUT/'r')
    parser.add_argument('--product', action='store_true')
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions required')
    for profile in args.profiles:
        result = review(args.out.resolve()/profile, args.product)
        (args.out/(profile+'.json')).write_text(json.dumps(result,indent=2)+'\n', encoding='utf-8')
        print('PASS', profile, result['memory'])
