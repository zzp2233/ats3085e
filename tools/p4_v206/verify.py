"""Read-only cross-checks, path and digest verification of the offline report."""
from collect import E,A,Z,T,W,U,G,P,read,capture,tool,writecsv
from budget import rows
import re,hashlib,sys,subprocess,json
from pathlib import Path
REPORT=A/'docs/P4_V2_0_V2.0.6_TLS迁移可行性评估报告.md'
def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()
def cross():
    r=U/'artifacts/board_test/V2/P4_V2_0_R16/V2.0.5/tmp/R10'
    app=U/'startup/app_release'
    assert digest(r/'app.elf')=='ed819c4e9cb736ed4245b67cf1cc214744bcc836d4691483d3e95e87d19ac3bb'
    assert digest(r/'app.map')=='f768a8e07ce768e2ec27ece7a5393c782bff64e2a1b7f57b011134ae82bad353'
    lines=[]
    for repo in [A,U]:
        lines.append(capture(['git','rev-parse','--show-toplevel','HEAD'],repo).strip())
    for name in ['spi_link_https.c','spi_link_file_slave.h','spi_link_dma_circular.h','spi_link_p4_file10_rx.h','spi_link_p4_packed_rx.h']:
        p=app/'demo'/name
        x=digest(p)+'  '+p.relative_to(U).as_posix()
        assert x in read(r/'sources.sha256')
        lines.append(x)
    lines+=['R10 archive '+str(r),digest(r/'app.elf'),digest(r/'app.map')]
    lines.extend(l for l in read(r/'macros.txt').splitlines() if re.search(r'^#define (P4_(R10_DIAG|X25519_REAL|PUT_AES_PSRAM|PUT_GCM_C4|FILE10_MIXED_REAL|FILE10_PUT)|SPI_(HTTPS_TLS_RESUME|LINK_BOOT_SYNC)) ',l))
    lines.extend(l for l in read(r/'nm.txt').splitlines() if re.search(r' (spi_https_(open|finish|close|write)|https_(connect|tcp_recv|tcp_send)|mbedtls_ssl_(set_bio|handshake|read|write)|__ram_end|__flash_end|sl_delivery_worker|__wrap_mbedtls_cipher_auth_encrypt)$',l))
    lines.extend(l for l in read(r/'app.map').splitlines() if 'mbedtls.lib(ssl_tls.o)' in l and any(i in l for i in ['0x8039986c','0x8039c1c0','0x8039e7cc']))
    lines+=['current UMA .d (not a new build)']
    lines.extend(l for l in read(app/'demo/build/obj/spi_link_https.d').splitlines() if 'mbedtls/' in l and ('config.h' in l or 'ssl.h' in l))
    for base in [app/'third_party/mbedtls',Z/'thirdparty/crypto/mbedtls/mbedtls']:
        lines.append(str(base))
        lines+=re.findall(r'^#define MBEDTLS_VERSION_STRING .*$',read(base/'include/mbedtls/version.h'),re.M)
    for name in ['M4','E5']:
        d=E/'tmp'/next(x['folder'] for x in rows(P/'links.csv') if x['profile']==name)
        types=['p4_local_job','p4_work','p4_spi_job','sfile_sender','sfile_http_files','k_thread']
        args=[tool('gdb'),'-nx','-batch','-iex','set auto-load off',str(d/'zephyr/zephyr.elf')]
        for obj in types:args+=['-ex','p sizeof(struct '+obj+')']
        lines+=[' '.join(args),capture(args)]
    (P/'cross.txt').write_text('\n'.join(lines),encoding='utf8')
    print('\n'.join(lines[-4:]))
def links():
    count=0
    for doc in (REPORT,E/'BUILD.md',E/'VERIFY.md',T/'README.md'):
        for target in re.findall(r'\]\(([^)]+)\)',read(doc)):
            if target.startswith('/D:/'):target=target[1:]
            assert (doc.parent/target).exists(),(doc.name,target)
            count+=1
    print(count,'links PASS')
def validate():
    matrix=rows(P/'links.csv')
    assert len({x['profile'] for x in matrix})==12
    for r in matrix:
        assert int(r['sram_used_B'])+int(r['sram_free_B'])==932864
        if r['profile']=='M5':
            assert int(r['sram_free_B'])==-14256
            continue
        assert int(r['flash_used_B'])+int(r['app_partition_free_B'])==0x1a5000
        assert int(r['bin_B'])==int(r['flash_used_B'])
        if r['profile'][-1] in '25':assert '<aes_cypher>' in read(P/(r['profile']+'.txt'))
    for x in rows(E/'throughput.csv'):
        if x['seconds']:assert abs(float(x['seconds'])*float(x['payload_Mbps'])-27.151888)<1e-8
        if x['max_spi_s']:assert abs(float(x['wait_after_control_s'])+float(x['spi_with_control_s'])-float(x['max_spi_s']))<1e-9
    for a in json.loads(read(E/'arm.json')):
        assert a['snap'][-1][2]==a['cap']-32
        if a['case']=='good' and a['profile'].endswith('3'):assert a['oom']
    print('capacities, speed and ARM cases PASS')
def manifest():
    entries=[REPORT,E/'BUILD.md',E/'VERIFY.md',E/'throughput.csv',E/'memory.csv',E/'arm.log',E/'arm.json',E/'queue.log']
    entries+=sorted(x for x in T.iterdir() if x.is_file())+sorted(P.glob('*.*'))
    for item in rows(P/'attempts.csv'):
        d=E/'tmp'/item['folder']
        entries.extend(d/p for p in ['run.json','run.log','CMakeCache.txt','zephyr/.config','build.ninja','zephyr_modules.txt',
                     'zephyr/linker.cmd','zephyr/zephyr.map','zephyr/zephyr.elf','zephyr/zephyr.bin','zephyr/zephyr_prebuilt.map'] if (d/p).is_file())
        entries.extend(p for p in (d/'CMakeFiles/app.dir').rglob('*.su') if 'p4_v206' in str(p) or 'mbedtls' in str(p) or p.name in ['p4_upload.c.su','system_app_shell.c.su'])
    assert len(set(entries))==len(entries)
    (E/'SHA256SUMS.txt').write_text(''.join(digest(x)+'  '+x.relative_to(A).as_posix()+'\n' for x in entries),encoding='utf8')
def verify():
    hashes=read(E/'SHA256SUMS.txt').splitlines()
    for line in hashes:
        sha,p=line.split('  ',1)
        assert not p.endswith('SHA256SUMS.txt') and digest(A/p)==sha,p
    print(len(hashes),'digests PASS')
if __name__=='__main__':
    if 'cross' in sys.argv:cross()
    elif 'seal' in sys.argv:validate();manifest();links();verify()
    else:validate();links();verify()
