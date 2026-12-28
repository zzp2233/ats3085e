from manifest import T,ROOT,SDK,APP,digest,json,freeze as contract

def freeze(check=False):
    contract(check=True)
    common=[T/'pair211.h',T/'wire.h',T/'binding.py']
    a=digest(common+[T/'host.c',T/'build.py',T/'identity.inc',APP/'CMakeLists.txt',APP/'p4_tls_bench.conf',
        *sorted(p for p in (T.parent/'p4_v208').glob('*') if p.suffix in ('.h','.c','.inc','.cmake')),
        *[APP/'src/main'/x for x in ('system_app_main.c','spi_link_ready.h','spi_link_file_protocol.h','spi_link_file_batch_protocol.h','spi_link_swap.h')],
        SDK/'zephyr/drivers/bluetooth/bt_drv.c',SDK/'zephyr/drivers/spi/spi_acts_spi2_circular.h'])
    m=json.loads((T/'contract.json').read_bytes())
    m.update(A=a[:12],ats_source=a)
    for name,content in [('build211.h','#define AID "'+a[:12]+'"\n'),
                         ('manifest.json',json.dumps(m,indent=2)+'\n')]:
        if check:
            if (T/name).read_bytes()!=content.encode():raise RuntimeError('stale '+name)
        else:
            (T/name).write_bytes(content.encode())
    print("ATS",a)

if __name__=="__main__": freeze()
