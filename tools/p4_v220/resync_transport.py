"""Exercise the linked W52 result classification. No physical SPI, keys or network."""
from argparse import ArgumentParser
from pathlib import Path
import re
from elftools.elf.elffile import ELFFile

from l45_spi_review import Host, PAD, b, digest, ROOT


class Link(Host):
    def __init__(self, elf, rc):
        super().__init__(elf,rc)
        # Host.s masks Thumb addresses. Byte-sized data symbols may be odd.
        with elf.open('rb') as source:
            symbols = ELFFile(source).get_section_by_name('.symtab')
            self.flags = {key:symbols.get_symbol_by_name(key)[0]['st_value']
                          for key in ('s_ready_faulted','sfile_boot_hard_fault')}

    def boundary(self, u, pc, size, name):
        if name == 'sfile_run_context':
            # Offsets refer to the guarded W52 p4_spi_context ARM layout.
            base = b.BASE
            u.mem_write(base+90,b'\x01')  # http.transport_fault
            u.mem_write(base+92,b'\x01')  # http.resync_confirmed
            key = self.fault
            for rule, off, value in (
                    ('no_ack',92,0),('not_transport',90,0),('ready_end',89,1),
                    ('http_complete',88,1),('have_http',74,200),('have_bytes',20,1),
                    ('wire_status',96,1),('response_error',24,1)):
                if rule == key:
                    u.mem_write(base+off,bytes([value]))
            for rule in ('s_ready_faulted','sfile_boot_hard_fault'):
                if key == rule:
                    u.mem_write(self.flags[rule],b'\x01')
        return super().boundary(u,pc,size,name)

    def run(self, explicit, path, fault):
        self.fault = fault
        ctx, spec, body = b.BASE, b.ats.SPEC, b.BASE+0x3000
        self.u.mem_write(ctx,bytes(512))
        self.u.mem_write(ctx+5,bytes([explicit]))
        self.u.mem_write(spec, path)
        self.u.mem_write(body,bytes(277))
        self.u.mem_write(PAD,b.pack(0x3103))
        rc = self.call('p4_spi_request',ctx,spec,body,0,277,b.ats.OUTPUT,64,
                       b.ats.RESULT,b.ats.RESULT+4)
        assert self.calls == [(2300000,0x1103)] and self.words_at(PAD,1) == (0x3103,)
        return rc


def verify(elf):
    header = (ROOT/'TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main/p4_upload.h').read_bytes()
    def define(key):
        return re.search(rb'#define P4_'+key+rb' "([^"]+)"',header)[1]
    prefix = b'POST\n'+define(b'ORIGIN')
    init = prefix+define(b'INIT_PATH')+b'\n\0'
    complete = prefix+define(b'COMPLETE_PATH')+b'\n\0'
    for explicit in (False,True):
        for fault in ('none','no_ack','not_transport','ready_end','http_complete',
                      'have_http','have_bytes','wire_status','response_error',
                      's_ready_faulted','sfile_boot_hard_fault'):
            rc = Link(elf,-77).run(explicit,init,fault)
            expected = {'none':-1012,'response_error':-1004}.get(fault,-1002)
            assert rc == expected,(fault,rc,expected)
        for err in (-110,-5):
            assert Link(elf,err).run(explicit,init,'none') == -1002
        assert Link(elf,-77).run(explicit,complete,'none') == -1002
        print('PASS', 'ATS_TLS' if explicit else 'LEGACY',
              '14 transport gates, SCLK normal, MOSI 1 at 2300000Hz, one dispatch')
    print('PASS linked transport',digest(elf))


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('elf',type=Path)
    if not __debug__:
        parser.error('assertions required')
    verify(parser.parse_args().elf.resolve())
