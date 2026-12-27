"""Collect keyless ATS build evidence, never disassemble data or a provisioned image."""
from build import E,A,Z,T,W,G
from pathlib import Path
import subprocess as sp,re,struct,csv,json,sys,hashlib
from elftools.elf.elffile import ELFFile
U=Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644')
P=E/'evidence'
P.mkdir(exist_ok=True)
def writecsv(file,rows):
    with file.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
        w.writeheader();w.writerows(rows)
def read(p):
    return p.read_text('utf8','replace')
def tool(name):
    return str(G/'bin'/('arm-none-eabi-'+name+'.exe'))
def capture(args,wd=A):
    return sp.check_output(args,cwd=wd,stderr=sp.STDOUT).decode('utf8','replace')
def raw(elf,sym):
    section=elf.get_section(sym['st_shndx'])
    i=sym['st_value']-section['sh_addr']
    return section.data()[i:i+sym['st_size']]
def compile_flags(folder,src):
    target=re.search(r'^build (.+?'+re.escape(src)+r'\.obj): ',read(folder/'build.ninja'),re.M)[1]
    command=capture(['ninja','-t','commands',target],folder).splitlines()[-1]
    pre=command.split(' -MD ')[0].removeprefix('ccache ')
    assert 'arm-none-eabi-gcc' in pre and ' -o ' not in pre
    flags=capture(pre+' -E -dM '+command.split(' -c ')[-1],folder)
    return command+'\n'+'\n'.join(sorted(x for x in flags.splitlines() if re.search(r'^#define (MBEDTLS_|P206_|P4_|CONFIG_(SE |AES_|NETWORKING |MBEDTLS|EPD_|P4_|HEAP_MEM|PSRAM|SPI_[23] |CPU_CORTEX)|__ARM_ARCH|__SIZEOF_POINTER__)',x)))
def collect():
    matrix=[];tries=[];sizes={};objs=[];stacks=[]
    for d in sorted((E/'tmp').glob('[EM][0-5]_*')):
        name=d.name[:2];z=d/'zephyr'
        log=read(d/'run.log')
        meta=json.loads(read(d/'run.json'))
        errors=[s[:400] for s in log.splitlines() if re.search('CMake Error|not an existing directory|error:|overflowed by|undefined reference|will not fit',s)]
        tries.append(dict(profile=name,folder=d.name,**meta,error=' / '.join(errors[:5])))
        if meta['rc']!=0:
            if name=='M5' and 'overflowed by' in log:
                assert 'overflowed by 14256' in log
                matrix.append(dict(profile=name,folder=d.name,status='预链接失败',sram_used_B=932864+14256,sram_free_B=-14256))
            continue
        config=read(z/'.config');cache=read(d/'CMakeCache.txt');ninja=read(d/'build.ninja')
        assert 'CONFIG_PSRAM_SIZE=0' in config and 'CONFIG_NETWORKING=y' not in config
        assert 'CONFIG_MBEDTLS=y' not in config and 'CONFIG_ZEPHYR_MBEDTLS_MODULE=y' in config
        assert 'P4_LOCAL_DEVICE_KEY' not in ninja and 'P4_DEVICE_KEY_FILE' not in cache
        assert 'BOARD:UNINITIALIZED=ats3085e_dev_watch_ext_nor' in cache and W.as_posix() in cache
        assert ('CONFIG_P4_R15_TRIM=y' in config)==(name[0]=='M')
        assert ('CONFIG_EPD_W52_READER=y' in config)==(name[0]=='E')
        path=z/'zephyr.elf'
        evidence=[d.name,
                  *[s for s in read(d/'zephyr_modules.txt').splitlines() if 'mbedtls' in s],
                  *[s for s in cache.splitlines() if re.match('^(P4_|P206|BOARD:|CMAKE_PROJECT_bt|CMAKE_C_COMPILER:|APPLICATION_SOURCE_DIR|WEST_PYTHON|ZEPHYR_BASE|OVERLAY_CONFIG)',s)]]
        evidence.extend(s for s in config.splitlines() if re.match(r'^(?:# )?CONFIG_(?:[A-Z_0-9]*STACK(?:_?SIZE)|HEAP_MEM_POOL_SIZE|RAM_POOL_PAGE_NUM|PSRAM_SIZE|XIP|FLASH_SIZE|SRAM_SIZE|EPD_|P4_|NETWORKING|SE\b|AES_|MBEDTLS|ZEPHYR_MBEDTLS|DMA_|SENSOR_MANAGER|NEWLIB_LIBC_MIN_REQUIRED_HEAP_SIZE|UI_MANAGER|BT_MANAGER|AUDIO_IN|INPUT_DEV_ACTS_TP_KEY|SLEEP_FUNC_IN_SRAM)',s))
        for src in ['p4_upload.c']+(['probe.c','ssl_cli.c'] if name[1]!='0' else []):
            evidence.append(compile_flags(d,src))
        if name[1] in '25':
            evidence.append(compile_flags(d,'drivers/se/aes.c'))
        with path.open('rb') as f:
            elf=ELFFile(f);assert elf['e_machine']=='EM_ARM' and elf.elfclass==32
            s={sym.name:sym for sym in elf.get_section_by_name('.symtab').iter_symbols() if sym.name}
            sec={s.name:s['sh_size'] for s in elf.iter_sections()}
            flash=s['_flash_used']['st_value']
            ram=s['_image_ram_end']['st_value']-0x2ff60400
            assert 'shell_p4uploadfile' in s and 'spi2_dma_rx' in s
            assert ram==int(re.findall(r'\sSRAM:\s+(\d+) B',log)[-1]) and flash==int(re.findall(r'FLASH:\s+(\d+) B',log)[-1])
            assert (name[1]!='0')==('p206_run' in s)
            if name[1]!='0':
                for k in ['p206_anchor','mbedtls_ssl_handshake','mbedtls_ssl_get_session','mbedtls_ssl_set_session','mbedtls_ssl_write','mbedtls_ssl_read','mbedtls_ssl_close_notify','mbedtls_ssl_free','mbedtls_ssl_set_hostname','mbedtls_x509_crt_parse_der','mbedtls_x509_crt_verify_restartable','mbedtls_ecdh_calc_secret','mbedtls_gcm_auth_decrypt','mbedtls_gcm_crypt_and_tag','p206_seed','se_trng_process']:
                    assert k in s,(name,k)
                assert ('aes_cypher' in s)==(name[1] in '25')
                assert 'mbedtls_net_connect' not in s
                data=raw(elf,s['p206_sizes'])
                names='context ssl conf x509 drbg session in_buffer out_buffer handshake transform p4_work p4_io'.split()
                sizes[name]=dict(zip(names,struct.unpack('<%dI'%(len(data)//4),data)))
                assert sizes[name]['in_buffer']==16429
                if int(name[1])>=3:assert 'p4_upload_run' in s
                for fn in ('p206_anchor','p206_run','mbedtls_ssl_handshake','mbedtls_aes_crypt_ecb','mbedtls_internal_aes_encrypt','aes_cypher'):
                    if fn not in s:continue
                    dis=capture([tool('objdump'),'-d','--disassemble='+fn,str(path)])
                    evidence.extend(l for l in dis.splitlines() if re.search(r'<\w+>:|[\t ]b(l|\.w|lx)?\s+[\da-f]+ <(?!\w+\+)',l))
            roots=sum(s[n]['st_size'] for n in s if re.fullmatch('spi_https_(?:uca_|digicert_)?root',n))
            mem=[]
            for section in elf.iter_sections():
                if section['sh_flags']&2 and section['sh_size']:
                    l=section['sh_addr'];h=l+section['sh_size']
                    if 0x2ff60400<=l<0x30044000:mem.append((l,h))
            end=0x2ff60400;holes=0
            for l,h in sorted(mem):
                holes+=max(0,l-end);end=max(h,end)
            holes+=0x2ff60400+ram-end
            matrix.append(dict(profile=name,folder=d.name,status='最终 ELF',flash_used_B=flash,flash_link_free_B=1966080-flash,
                  app_partition_free_B=0x1a5000-flash,bin_B=(z/'zephyr.bin').stat().st_size,text_B=sec['text'],rodata_B=sec['rodata'],DER_in_rodata_B=roots,
                  sram_used_B=ram,sram_free_B=932864-ram,bss_B=sec['bss'],noinit_B=sec['noinit'],section_gaps_B=holes,
                  share_used_B=sec['_SHARE_RAM_BSS_SECTION_NAME'],remaining_share_B=20991-sec['_SHARE_RAM_BSS_SECTION_NAME'],
                  newlib_B=s['heap_base']['st_size'],system_pool_B=s['sys_pool_buffer']['st_size'],kernel_heap_B=s['kheap__system_heap']['st_size'],
                  p206_extra_B=s['p206_extra']['st_size'] if 'p206_extra' in s else 0))
            for x in elf.get_section_by_name('.symtab').iter_symbols():
                n=x.name
                if not n:continue
                addr=x['st_value'];sz=x['st_size']
                if (sz and (0x2ff00000<=addr<0x30044000 and (sz>=256 or re.search('heap|stack|p206|se_lock|g_aesdev|_pool',n)))) or re.search('^(p206_|mbedtls_|spi_https_.*root|p4_upload_run|shell_p4|aes_cypher|se_trng_|audio_record_|epd_native_pdf|epd_worker|__init_sys_init_p206|r11_storage)',n):
                    objs.append(dict(profile=name,symbol=n,addr=hex(addr),bytes=sz))
        for item in (d/'CMakeFiles/app.dir').rglob('*.su'):
            if not any(k in str(item) for k in ['mbedtls','p4_v206','drivers\\se','p4_upload','system_app_shell']):continue
            for line in read(item).splitlines():
                p=line.split('\t')
                if len(p)==3:stacks.append(dict(profile=name,place=p[0],bytes=p[1],type=p[2]))
        (P/(name+'.txt')).write_text('\n'.join(evidence),encoding='utf8')
        print(name,flash,ram,sizes.get(name,{}),flush=True)
    matrix=list({i['profile']:i for i in matrix}.values())
    for k,data in [('attempts',tries),('links',matrix),('symbols',objs),('stack',stacks)]:
        writecsv(P/(k+'.csv'),data)
    (P/'sizes.json').write_text(json.dumps(sizes,indent=2))
    print(len(matrix),'matrix',len(tries),'attempts')
if __name__=='__main__':collect()
