"""Run both production FILE10 endpoints as ARM code with the existing DMA model.

No serial ports. This verifies protocol and modeled ownership, not real timing
or cache coherency. Reuses the repositories' platform harnesses.
"""
from pathlib import Path
import argparse
import importlib.util
import json
import struct
import subprocess
import sys
import zlib

from unicorn import UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_PC, UC_ARM_REG_LR, UC_ARM_REG_SP
import test_spi_block2_host as host

ROOT = Path(__file__).resolve().parents[1]
SDK = Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644')
MAIN = ROOT / 'TAG_ZS3085E_241230/application/bt_watch_no_psram/src/main'
GCC = SDK / 'startup/app_release/app_tools/cross_tools/gcc-arm-none-eabi/bin/arm-none-eabi-gcc.exe'
sys.path.insert(0, str(SDK / 'tests'))
spec = importlib.util.spec_from_file_location('slave_v11', SDK / 'tests/test_spi_circular_v11.py')
slave = importlib.util.module_from_spec(spec)
spec.loader.exec_module(slave)


def build(out):
    base = out / 'host_base'
    # Generate the established SDK stubs, then compile the new production code.
    subprocess.run([sys.executable, str(ROOT / 'tests/test_spi_circular_host_v11.py'),
                    '--build-dir', str(base), 'HostTests.test_rx_audit_allocation_failure_never_opens_dma'], check=True)
    h = (base / 'circular_command.c').read_text(encoding='utf-8') + r'''
#ifndef EOVERFLOW
#define EOVERFLOW 75
#endif
#include "spi_link_file_batch_host.h"
static uint8_t test_tx[SFILE10_SLOTS][SWAP_BLOCK_SIZE];
static struct sfile10_sender test_sender;
static struct sfile10_crc_cache test_crc_cache;
static uint32_t test_pattern[SFILE10_PATTERN_WORDS];
uint32_t test_size=48000, test_bad=UINT32_MAX, test_fault, test_tid=1, test_file;
uint32_t result_crc, result_resent, result_ack_bad, result_frames, result_batches;
uint32_t result_data_waits, result_control_waits;
uint32_t result_group_limit;
int probe_file10(void) {
    memset(&test_sender,0,sizeof(test_sender));
    test_sender.tx=test_tx;
    test_sender.sequence=sfile10_next_sequence;
    test_sender.file.tid=test_tid;
    test_sender.file.bad_block=test_bad;
    test_sender.file.size=test_size;
    test_sender.file.crc=UINT32_MAX;
    test_sender.file.read_block=sfile_read_generated;
    if(!test_file) {
        sfile10_init_pattern(test_pattern);
        test_sender.file.source=test_pattern;
        test_sender.file.read_block=sfile10_read_generated;
    }
    sfile10_crc_cache_init(&test_crc_cache);
    test_sender.file.crc_cache=&test_crc_cache;
    uint8_t params[8];
    sfile_put32(params,SFILE10_COOKIE);params[4]=test_fault;
    int ret=sfile10_control(&test_sender,SFILE10_HELLO,0,params,5);
    sfile_put32(params,test_size);
    if(!ret && test_file) {
        memcpy(params+4,"test",4);
        ret=sfile10_control(&test_sender,SFILE_START,0,params,8);
    }
    else if(!ret)ret=sfile10_control(&test_sender,SFILE_START_RAM,0,params,4);
    if(!ret)ret=sfile10_body(&test_sender);
    sfile_put32(params,test_sender.file.crc^UINT32_MAX);
    if(!ret)ret=sfile10_control(&test_sender,SFILE_FINISH,0,params,4);
    if(ret && test_file && !test_sender.link_failed) {
        (void)sfile10_control(&test_sender,SFILE_ABORT,0,NULL,0);
    }
    result_crc=test_sender.file.crc^UINT32_MAX;
    result_resent=test_sender.file.resent;
    result_ack_bad=test_sender.invalid_acks;
    result_frames=test_sender.file.transfers;
    result_batches=test_sender.batches;
    result_data_waits=test_sender.data_timing.waits;
    result_control_waits=test_sender.control_timing.waits;
    result_group_limit=test_sender.group_limit;
    sfile10_next_sequence=test_sender.sequence;
    return ret;
}
int probe_file10_pattern(void) {
    static const uint32_t indices[] = {0, 1, 255, 256, 9999, UINT32_MAX};
    static const unsigned int lengths[] = {0, 1, 2, 3, 15, 16, 17, 255, 256, 257, 479, 480};
    uint8_t fast[482] __attribute__((aligned(4)));
    uint8_t ref[480];
    sfile10_init_pattern(test_pattern);
    for(unsigned int i=0; i<sizeof(indices)/sizeof(*indices); ++i) {
        for(unsigned int j=0; j<sizeof(lengths)/sizeof(*lengths); ++j) {
            unsigned int n=lengths[j];
            sfile_read_generated(NULL,indices[i],ref,n,false);
            for(unsigned int offset=0; offset<2; ++offset) {
                memset(fast,0x5a,sizeof(fast));
                sfile10_read_generated(test_pattern,indices[i],fast+offset,n,true);
                if(fast[offset+n]!=0x5a || (offset && fast[0]!=0x5a)) return 1;
                for(unsigned int k=0; k<n; ++k) if(fast[offset+k]!=ref[k]) return 1;
            }
        }
    }
    return 0;
}
'''
    hp = out / 'file10_host.c'
    hp.write_text(h, encoding='utf-8')
    host.ELF = out / 'file10_host.elf'
    subprocess.run([str(GCC), '-mcpu=cortex-m4', '-mthumb', '-DSPI_LINK_FILE_BATCH=1', '-O0', '-Wall', '-Wextra', '-Werror',
                    '-Wno-unused-function', '-fno-builtin', '-nostdlib', '-Wl,-e,probe_file10',
                    '-Wl,-Ttext=0x100000', '-Wl,-Tdata=0x20000800', '-Wl,--section-start=.bss=0x20002000',
                    '-I', str(MAIN), '-I', str(base), str(hp), '-lgcc', '-o', str(host.ELF)], check=True)
    h = slave.old.HARNESS.replace('#include "spi_link_dma_slave.h"',
        '#define LINK_DMA_CIRCULAR 1\n#include "spi_link_dma_slave.h"\n' +
        slave.DELIVERY_OSA + '\n#include "spi_link_dma_circular.h"') + slave.EXTRA
    h = ('#define SPI_LINK_FILE_BATCH 1\n#define SPI_LINK_PACKED_PROBE 1\n'
         '#define SPI_LINK_FILE_BATCH_CHECK_FILE "spi_rx_p183431.bin"\n') + h + r'''
uint32_t test_sequence=1;
unsigned int test_cursor;
static struct lc_file10_timing test_timing;
int probe_file10_arm(void) {
    memset(lc_file10_reply,0,SWAP_BLOCK_SIZE);
    sfile_put32(lc_file10_reply+SFILE_HEADER,SFILE10_COOKIE);
    sfile_frame(lc_file10_reply,SFILE_SLAVE,SFILE10_HELLO,0,0,0,4);
    return lc_batch_arm_with_reply(lc_file10_reply);
}
int probe_file10_receive(void) { return lc_file10_receive(test_sequence, &test_cursor, &test_timing); }
int probe_file10_grant(void) { return ld_ready_publish(); }
void probe_file10_check_file(void) { lc_file10_check_file(); }
uint32_t probe_file10_committed(void) {return sl_file.committed;}
uint32_t probe_file10_crc(void) {return sl_file.crc^UINT32_MAX;}
uint32_t probe_file10_profile_frames(void) {return test_timing.data_frames + test_timing.other_frames;}
uint32_t probe_file10_profile_batches(void) {return test_timing.full_batches + test_timing.short_batches;}
uint32_t probe_file10_profile_reported(void) {return test_timing.reported;}
uint32_t probe_file10_profile_ack_updates(void) {return test_timing.ack_updates;}
'''
    sp = out / 'file10_slave.c'
    sp.write_text(h, encoding='utf-8')
    slave.ELF = out / 'file10_slave.elf'
    exports = ['probe_reset', 'probe_ready_init', 'probe_claim', 'probe_circ_reset', 'probe_circ_run', 'probe_file10_arm',
               'probe_file10_receive', 'probe_file10_grant', 'probe_file10_check_file', 'probe_file10_committed', 'probe_file10_crc',
               'probe_file10_profile_frames', 'probe_file10_profile_batches', 'probe_file10_profile_reported',
               'probe_file10_profile_ack_updates']
    subprocess.run([str(GCC), '-mcpu=cortex-r4', '-mthumb', '-mfloat-abi=soft', '-O0',
                    '-fno-builtin', '-ffunction-sections', '-fdata-sections', '-nostdlib', '-Wl,--gc-sections'] +
                   ['-Wl,--undefined=' + n for n in exports] +
                   ['-Wl,-e,probe_reset', '-Wl,-Ttext=0x100000', '-Wl,-Tdata=0x7e040800',
                    '-Wl,--section-start=.bss=0x7e041000', '-I', str(SDK / 'startup/app_release/demo'),
                    '-I', str(SDK / 'startup/app_release/common/include'), str(sp), '-o', str(slave.ELF)], check=True)


class SlaveModel(slave.Model):
    def on_code(self, uc, addr, size, data):
        # Register side effects are processed immediately after MMIO writes;
        # SDK callbacks and fault injection only need function entry hooks.
        # Avoid repeatedly reading the entire register model for arithmetic
        # instructions inside the real CRC routines.
        if not hasattr(self, '_entries'):
            self._entries = {v & ~1 for v in self.symbols.values()}
        if addr and addr not in self._entries and not self.pending:
            return
        super().on_code(uc, addr, size, data)


class Link:
    def __init__(self, pre_complete=False, corruption=None, group_capacity=96000):
        slave.PACKED, slave.DMA_BYTES = True, 1024
        self.s = s = SlaveModel()
        s.enable_files()
        # UMA V7 now maps the full group arena in enable_files().
        if not any(lo <= 0x2100C000 and hi >= 0x21017FFF for lo, hi, _ in s.uc.mem_regions()):
            s.uc.mem_map(0x2100C000, 0xC000)
        malloc_address = s.symbols['malloc'] & ~1
        original_malloc = s.fs_hooks[malloc_address]

        def allocate_group(size, *args):
            if size <= 48000:
                return original_malloc(size, *args)
            if size > group_capacity:
                return 0
            assert not s.group_allocated
            s.group_allocated = size
            return 0x21000000

        s.fs_hooks[malloc_address] = allocate_group
        self.group_capacity = group_capacity
        assert s.call('probe_ready_init') == 0
        assert s.call('probe_claim') == 0
        assert s.call('probe_file10_arm') == 0
        extra = s.symbols['lc_batch_extra_rx']
        s.rx_slots.extend(extra + 64 + i * 1152 for i in range(8))
        s.tx_slots = [s.tx, s.symbols['lc_tx1'] + 64] * 5
        assert s.call('probe_file10_grant') == 0
        self.dma_starts = dict(s.starts)
        self.h = host.Model()
        self.pending = []
        self.sequence = 1
        self.pre_complete = pre_complete
        self.corruption = corruption
        self.corrupted = False
        self.batch_sizes = []
        self.data_indices = []
        self.deferred_tails = []
        self.credit = False
        self.transfer_pending = False
        for name in ['swap_ready_wait_timeout', 'swap_ready_consume', 'spi_acts_spi2_circular_transfer']:
            address = self.h.sym[name] & ~1
            self.h.uc.hook_add(UC_HOOK_CODE, self.hook, begin=address, end=address)

    def hook(self, uc, address, size, _):
        h, s = self.h, self.s
        def returned(value):
            uc.reg_write(UC_ARM_REG_R0, value & 0xffffffff)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        if address == h.sym['swap_ready_wait_timeout'] & ~1:
            assert not self.pending, 'READY wait inside a granted batch'
            uc.mem_write(uc.reg_read(UC_ARM_REG_R0), bytes(4))
            returned(0)
        elif address == h.sym['swap_ready_consume'] & ~1:
            assert not self.credit
            self.credit = True
            returned(0)
        elif address == h.sym['spi_acts_spi2_circular_transfer'] & ~1:
            self.transfer_pending = True
            uc.emu_stop()

    def transfer(self):
        h, s, uc = self.h, self.s, self.h.uc
        assert self.credit
        frame = bytes(uc.mem_read(uc.reg_read(UC_ARM_REG_R1), 512))
        slot, count = len(self.pending), frame[504]
        assert frame[505] == slot and struct.unpack_from('<I', frame, 500)[0] == self.sequence
        if frame[2] == 2:
            self.data_indices.append(struct.unpack_from('<I', frame, 8)[0])
        # Hardware shifts the immutable TX prepared for this credit. The
        # model receives all frames when the credit completes below.
        first = s.r(s.symbols['test_cursor'])
        reply = bytes(s.uc.mem_read(s.tx_slots[(first + slot) % 10], 1024))[::2]
        if self.corruption == 'persistent-ack' and reply[2] == 7 and reply[16] == 3:
            reply = reply[:510] + bytes([reply[510] ^ 1, reply[511]])
        uc.mem_write(uc.reg_read(UC_ARM_REG_R2), reply)
        self.pending.append(frame)
        if len(self.pending) == count:
            self.finish_batch()
            self.credit = False
        uc.reg_write(UC_ARM_REG_R0, 0)
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    def finish_batch(self):
        s = self.s
        frames = list(self.pending)
        self.pending.clear()
        self.batch_sizes.append(len(frames))
        if self.corruption == 'persistent-data':
            for i, frame in enumerate(frames):
                if frame[2] == 2 and struct.unpack_from('<I', frame, 8)[0] == 0:
                    frames[i] = frame[:510] + bytes([frame[510] ^ 1, frame[511]])
        if self.corruption in ['envelope', 'last-data'] and not self.corrupted and any(f[2] == 2 for f in frames):
            f = bytearray(frames[-1])
            if self.corruption == 'envelope':
                f[504] ^= 1
            elif self.corruption == 'last-data':
                f[510] ^= 1
            frames[-1] = bytes(f)
            self.corrupted = True
        sent = []
        first = s.r(s.symbols['test_cursor'])
        prefetched = s.tx_slots[(first + len(frames)) % 10]
        prefill = bytes(s.uc.mem_read(prefetched, 1024))
        cache_start = len(s.cache_calls)
        deferred_tail = frames[-1][2] == 2
        ready_count = len(s.ready_tokens)
        tail_checked = False
        def send_one():
            slot = len(sent)
            s.send(frames[slot], (first + slot) % 10)
            sent.append(slot)
        if self.pre_complete:
            for _ in frames:
                send_one()
        def observe(model, address):
            nonlocal tail_checked
            if address == model.symbols['lc_snapshot'] & ~1 and len(sent) < len(frames):
                send_one()
            if deferred_tail and address == model.symbols['sl_file_receive'] & ~1:
                shadow = model.uc.reg_read(UC_ARM_REG_R0)
                if model.uc.mem_read(shadow + 505, 1)[0] == len(frames) - 1:
                    assert len(model.ready_tokens) == ready_count + 1, 'tail DATA dispatched before GPIO flipped'
                    # Simulate immediate reuse of the physical RX slot once READY is out.
                    model.uc.mem_write(model.rx_slots[(first + len(frames) - 1) % 10], bytes(1024))
                    tail_checked = True
        s.inject = observe
        s.w(s.symbols['test_sequence'], self.sequence)
        ret = s.call('probe_file10_receive')
        s.inject = None
        if ret:
            assert len(s.ready_tokens) == ready_count, 'faulty batch published READY'
        assert ret == 0, ('slave DMA boundary', ret, self.sequence, len(frames), self.corruption)
        assert tail_checked == deferred_tail
        if tail_checked:
            self.deferred_tails.append(len(frames))
        assert s.uc.reg_read(UC_ARM_REG_PC) == 0x110000, 'slave did not return'
        assert len(sent) == len(frames), (len(sent), len(frames))
        assert bytes(s.uc.mem_read(prefetched, 1024)) == prefill, 'CPU rewrote the prefetched TX slot'
        assert ('ld_cache_clean', prefetched) not in s.cache_calls[cache_start:]
        assert dict(s.starts) == self.dma_starts, 'FILE10 restarted DMA during a session'
        self.sequence += 1

    def run(self, size, bad=0xffffffff, fault=0, tid=1, expected_ret=0, file_mode=False):
        h, s = self.h, self.s
        for name, value in [('test_size', size), ('test_bad', bad), ('test_fault', fault),
                            ('test_tid', tid), ('test_file', int(file_mode))]:
            h.set(name, value)
        h.uc.reg_write(UC_ARM_REG_SP, 0x2000f000)
        h.uc.reg_write(UC_ARM_REG_LR, 0x110001)
        pc = h.sym['probe_file10']
        while True:
            self.transfer_pending = False
            h.uc.emu_start(pc | 1, 0x110000, count=10000000)
            if not self.transfer_pending: break
            self.transfer()
            pc = h.uc.reg_read(UC_ARM_REG_PC)
        ret = h.uc.reg_read(UC_ARM_REG_R0)
        assert h.uc.reg_read(UC_ARM_REG_PC) == 0x110000, 'host did not return'
        if ret & 0x80000000: ret -= 0x100000000
        assert ret == expected_ret, ('host protocol failure', ret, size, bad, fault)
        if ret:
            assert s.call('probe_file10_committed') == 0
            return dict(bytes=size, corruption=self.corruption, ret=ret,
                        resent=h.get('result_resent'), frames=h.get('result_frames'))
        data = bytes((i // 480 ^ (i // 480 >> 8) ^ ((i % 480) * 29)) & 255 for i in range(size))
        expected = zlib.crc32(data)
        assert h.get('result_crc') == expected
        assert s.call('probe_file10_crc') & 0xffffffff == expected
        assert s.call('probe_file10_committed') == 1
        assert h.get('result_resent') == (int(bad != 0xffffffff) + int(self.corruption == 'last-data'))
        assert h.get('result_ack_bad') == int(fault != 0)
        assert h.get('result_data_waits') + h.get('result_control_waits') == h.get('result_batches')
        slave_batches, slave_frames = s.call('probe_file10_profile_batches'), s.call('probe_file10_profile_frames')
        assert slave_batches == h.get('result_batches'), (size, slave_batches, h.get('result_batches'))
        assert slave_frames == h.get('result_frames'), (size, slave_frames, h.get('result_frames'))
        assert s.call('probe_file10_profile_reported') == 1
        ack_updates = s.call('probe_file10_profile_ack_updates')
        group = 100 if min(size, 96000) > self.group_capacity else 200
        assert h.get('result_group_limit') == group
        if file_mode:
            assert s.files[b'spi_rx_test'] == data
            assert s.storage_writes == [(0, group * 480), (group * 480, size - group * 480)]
        if bad == 0xffffffff and not fault and not self.corruption and not file_mode:
            group_bytes = group * 480
            assert ack_updates == 3 + (size + group_bytes - 1) // group_bytes, (size, ack_updates)
        return dict(bytes=size, bad=bad, fault=fault, pre_complete=self.pre_complete,
                    resent=h.get('result_resent'), frames=h.get('result_frames'), ack_updates=ack_updates,
                    group=group, file_mode=file_mode, crc32=f'{expected:08x}')

    def check_pattern(self):
        uc = self.h.uc
        uc.reg_write(UC_ARM_REG_SP, 0x2000f000)
        uc.reg_write(UC_ARM_REG_LR, 0x110001)
        uc.emu_start(self.h.sym['probe_file10_pattern'] | 1, 0x110000, count=10000000)
        assert uc.reg_read(UC_ARM_REG_PC) == 0x110000 and uc.reg_read(UC_ARM_REG_R0) == 0


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--build-dir', type=Path, required=True)
    p.add_argument('--negative-only', action='store_true')
    args = p.parse_args()
    out = args.build_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    build(out)
    results = []
    if args.negative_only:
        for corruption, expected in [('persistent-data', -74), ('persistent-ack', -110)]:
            link = Link(pre_complete=True, corruption=corruption)
            result = link.run(480, expected_ret=expected)
            if corruption == 'persistent-data': assert result['resent'] == 3
            else: assert link.h.get('result_ack_bad') == 15
            results.append(result)
            print('PASS bounded failure', corruption, flush=True)
        link = Link(pre_complete=True)
        previous = b'spi_rx_p183431.bin'
        link.s.call('probe_file10_check_file')
        assert previous not in link.s.files
        assert f'name={previous.decode()} open=failed' in link.s.logs[-1]
        link.s.files[previous] = bytearray(b'saved file')
        link.s.call('probe_file10_check_file')
        assert f'name={previous.decode()} bytes=10 close=0' in link.s.logs[-1]
        fwrite_address = link.s.symbols['um_fs_fwrite'] & ~1
        write = link.s.fs_hooks[fwrite_address]

        def short_second_group(buffer, element_size, count):
            if link.s.file_position == 96000:
                assert count == 96000
                count = 1536
            return write(buffer, element_size, count)

        link.s.fs_hooks[fwrite_address] = short_second_group
        result = link.run(401*480, expected_ret=4, file_mode=True)
        assert link.s.storage_writes == [(0, 96000), (96000, 1536)]
        assert any('fail=group_write tid=1 block=200 offset=96000 requested=96000 written=1536' in l
                   for l in link.s.logs)
        assert any('stage_pos=97536 stage_bytes=97536 total_bytes=192480' in l for l in link.s.logs)
        assert link.s.files == {previous: b'saved file'}
        results.append(dict(result, failure='group_write', requested=96000, written=1536))
        print('PASS read-only probe, short-write evidence and temporary file cleanup', flush=True)
        (out / 'negative_result.json').write_text(json.dumps(dict(result='PASS', cases=results), indent=2))
        return
    Link().check_pattern()
    print('PASS reference payload, repetition, alignment and tail guards', flush=True)
    for size in [0, 1, 480, 481, 9*480, 10*480, 11*480, 100*480, 100*480+1, 103*480]:
        link = Link(pre_complete=bool(size % 2))
        results.append(link.run(size))
        print('PASS tail', size, flush=True)
    for bad, fault in [(17, 0), (0xffffffff, 1), (0xffffffff, 2), (17, 1), (17, 2), (99, 1)]:
        link = Link(pre_complete=True)
        results.append(link.run(101*480, bad=bad, fault=fault))
        print('PASS repair', bad, fault, flush=True)
    results.append(Link(pre_complete=True).run(201*480, bad=199, fault=1))
    print('PASS 200-block group, high bitmap bit and rollover', flush=True)
    link = Link(pre_complete=True)
    results.append(link.run(17*480, bad=16, fault=1))
    assert link.deferred_tails == [10, 7]
    print('PASS corrupt DATA at short-credit tail after GPIO READY', flush=True)
    results.append(Link(pre_complete=True, group_capacity=48000).run(101*480, bad=99, fault=2))
    print('PASS allocation fallback to 100-block groups', flush=True)
    results.append(Link(pre_complete=True).run(200*480+1, bad=199, fault=1, file_mode=True))
    print('PASS file writes, readback and repair across expanded group boundary', flush=True)
    link = Link(pre_complete=True, corruption='last-data')
    results.append(link.run(100*480))
    link = Link()
    results.append(link.run(11*480))
    results.append(link.run(11*480, tid=2))
    print('PASS repeated sessions', flush=True)
    try:
        Link(pre_complete=True, corruption='envelope').run(10*480)
    except AssertionError as exc:
        assert exc.args[0][0] == 'slave DMA boundary' and exc.args[0][1] == -217, exc
        print('PASS corrupt envelope fails closed', flush=True)
    else:
        raise AssertionError('corrupt transport envelope accepted')
    (out / 'result.json').write_text(json.dumps(dict(result='PASS', cases=results, envelope_rejected=True), indent=2))


if __name__ == '__main__':
    main()
