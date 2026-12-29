"""Replay the legacy INIT to CAP handoff on keyless W52 and R10 ARM images."""
import io
import struct
import sys
from pathlib import Path

import business as sim

m = sim.m
sys.modules['emulate'] = m.v7
from pair_live217 import LivePeer, ELF

# W52 sim2 and R10 LIVE structure offsets (checked against the two ARM images).
CTX = sim.BASE + 0xc000
START_HTTP, META, FINISH, READ, ABORT = 13, 14, 5, 15, 6
TID = 21703


class Peer(LivePeer):
    def init_target(self, approve):
        super().init_target(approve)
        pc = self.sym['spi_https_response_body'] & ~1
        self.cpu.hook_add(m.v7.unicorn.UC_HOOK_CODE, self.hook, 'response', begin=pc, end=pc)

    def hook(self, c, addr, size, name):
        if name == 'response':
            c.reg_write(m.v7.R, 0x81060000)
        elif name == 'OsaSemaphoreAcquire' and c.reg_read(m.v7.R) == 18:
            c.reg_write(m.v7.R, 0)  # completed legacy worker
        else:
            return super().hook(c, addr, size, name)
        c.reg_write(m.v7.PC, c.reg_read(m.v7.LR))

    def start_http(self):
        # Existing Legacy heap model accepts a 32-byte group and 64-byte metadata.
        payload = struct.pack('<I48xH', 32, 64)
        rc, reply = self.pair(m.frame(START_HTTP, TID, 0, 1, payload))
        assert not rc and reply[16:18] == bytes([START_HTTP, 0])
        return reply

    def complete_worker(self, response):
        # Model successful POST delivery, leaving the ACK and page lifetime to R10.
        sf = self.sym['sl_file']
        job = self.sym['sl_delivery']
        self.cpu.mem_write(self.sym['spi_https_result'], struct.pack('<HH', 200, len(response)))
        self.cpu.mem_write(0x81060000, response)
        self.cpu.mem_write(job + 38, b'\1')  # finish
        self.cpu.mem_write(sf + 95, b'\1')  # delivery_pending
        self.call('sl_file_free_group')
        assert not self.call('sl_file_poll_delivery')
        assert self.cpu.mem_read(sf + 87, 1) == b'\0' and self.cpu.mem_read(sf + 90, 1) == b'\1'
        assert self.word(sf + 112) and self.cpu.mem_read(sf + 164, 1) == b'\1'


class Handoff(sim.W52):
    def __init__(self, *args):
        super().__init__(*args)
        # Device.s clears the Thumb bit even for byte-aligned data symbols.
        table = sim.ats.ELFFile(io.BytesIO(args[0].read_bytes())).get_section_by_name('.symtab')
        # V220 DONE resync adds a fifth flag before wire_status. The sender
        # requires 8-byte alignment, so it moves by 8 in that profile alone.
        self.sender_addr = CTX + (104 if b'INIT_RESYNC\0' in args[0].read_bytes() else 96)
        self.u.mem_write(table.get_symbol_by_name('sfile_pair_mode')[0]['st_value'], b'\1')
        self.u.mem_write(CTX + 5, self.table[36:37])  # struct p4_io.ats_tls
        self.first_slot = None
        self.ops = []
        # Execute swap_ready_consume on both images, including when inlined.
        self.ready_addr = table.get_symbol_by_name('s_ready_expected')[0]['st_value']
        self.ready_value = self.u.mem_read(self.ready_addr, 1)[0]
        for name in ('device_get_binding k_heap_free sys_wake_lock sys_wake_unlock '
                     'swap_ready_begin_internal swap_ready_boot_probe swap_ready_end '
                     'spi_acts_spi2_circular_open spi_acts_spi2_circular_close '
                     'sfile_entropy_fill sfile_wait_ready sfile_control sfile_send_body_groups '
                     'spi_acts_spi2_circular_transfer '
                     'shell_fprintf p4_spi_stack.isra.0').split():
            for sym in table.get_symbol_by_name(name):
                pc = sym['st_value'] & ~1
                self.u.hook_add(sim.ats.UC_HOOK_CODE, self.platform, name, begin=pc, end=pc)

    def hook(self, u, pc, size, op):
        a, b, n, d = (u.reg_read(r) for r in sim.R)
        if op == 'legacy' and not self.inits:
            length = self.words_at(u.reg_read(sim.UC_ARM_REG_SP), 1)[0]
            self.response = self.post(self.string(b), bytes(u.mem_read(n, length))).ljust(601)
            assert len(self.response) == 601
            u.reg_write(sim.R[0], CTX)
            u.reg_write(sim.UC_ARM_REG_PC, self.s['p4_spi_request'] | 1)
        elif op == 'sys_clock_cycle_get_32':
            u.reg_write(sim.R[0], TID - 1)
            u.reg_write(sim.UC_ARM_REG_PC, u.reg_read(sim.UC_ARM_REG_LR))
        elif op == 'k_heap_alloc' and b == 480:
            u.reg_write(sim.R[0], CTX + 1024)
            u.reg_write(sim.UC_ARM_REG_PC, u.reg_read(sim.UC_ARM_REG_LR))
        else:
            return super().hook(u, pc, size, op)

    def platform(self, u, pc, size, name):
        rc = int(name == 'device_get_binding')
        if name == 'spi_acts_spi2_circular_transfer':
            self.ready_value ^= int(self.first_slot is None)
            assert u.mem_read(self.ready_addr, 1)[0] == self.ready_value, 'READY must flip once per pair'
            _, tx, rx, _ = (u.reg_read(r) for r in sim.R)
            frame = bytes(u.mem_read(tx, 512))
            assert struct.unpack_from('<I', frame, 4)[0] == TID
            u.mem_write(rx, self.previous)
            if self.case == 'release_lost' and self.previous[16] == ABORT:
                assert not self.board.legacy
                rc = -5  # transfer error while receiving the release ACK
            elif self.first_slot is None:
                self.first_slot = frame
            else:
                rc, self.previous = self.board.pair(self.first_slot, frame)
                assert not rc
                self.first_slot = None
        elif name == 'sfile_control':
            sender, cmd, offset, _ = (u.reg_read(r) for r in sim.R)
            assert sender == self.sender_addr
            self.ops.append((cmd, offset))
            if cmd == START_HTTP:
                self.previous = self.board.start_http()
            elif cmd == FINISH:
                if self.case == 'init_failed':
                    rc = -5
                else:
                    self.board.complete_worker(self.response)
                    u.mem_write(CTX + 40 + 34, struct.pack('<HH', 200, len(self.response)))
                    # Resume after synthetic FINISH with real READ and ABORT pairs.
                    u.mem_write(sender + 168, struct.pack('<H', 4))
            elif cmd in (READ, ABORT):
                return
            else:
                assert cmd == META, cmd
        u.reg_write(sim.R[0], rc)
        u.reg_write(sim.UC_ARM_REG_PC, u.reg_read(sim.UC_ARM_REG_LR))

    def dispatch(self, pair, slots=None):
        token = super().dispatch(pair, slots)
        if pair[0][2] == m.CAP:
            print('CAP error', m.words(self.reply[16:480])[25], 'legacy allocations', len(self.board.legacy))
        return token

    def run(self, expected):
        rc = self.call('p4_v217_upload', sim.WORK, sim.ats.SPEC, sim.ats.RECORD, sim.IO)
        print(self.case, 'rc', rc, 'controls', self.ops, 'flow', self.flow, 'blocks', self.blocks,
              'sockets', self.board.sockets, 'events', self.events, flush=True)
        controls = [(START_HTTP, 0), (META, 0), (FINISH, 0)]
        if self.case != 'init_failed':
            controls.extend([(READ, 0), (READ, 400)])
            if self.case != 'legacy':
                controls.append((ABORT, 0))
        assert self.ops == controls
        assert (rc, self.puts, self.inits, self.completes) == expected
        assert not self.bus and not self.board.live
        assert self.board.sockets == self.board.closes == self.puts
        assert self.legacy == int(self.case == 'legacy')
        if self.puts:
            assert not self.board.legacy
            assert self.proofs == [(0, len(self.data), sim.SHA(self.data))]
            if self.case == 'truncated_eof':
                assert self.flow == ['init', 'tls', 'bus_release', 'init']
                assert ('PUT_UNCONFIRMED', -1009, 200) in self.events
                assert not any(s == 'SYNC_SUCCESS' for s, _, _ in self.events)
            else:
                assert self.flow == ['init', 'tls', 'bus_release', 'init', 'complete']
                assert ('PUT_HTTP', 201, len(self.data)) in self.events
        if rc and not self.puts:
            assert not self.blocks and self.flow == ['init']
        if not rc:
            assert ('SYNC_SUCCESS', 0, len(self.data)) in self.events


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('assertions required')
    m.Board, m.ELF = Peer, ELF
    sim.W52 = Handoff
    sim.CASES.update(init_failed=(-1002, 0, 1, 0), release_lost=(-1002, 0, 1, 0))
    sim.main(Path(sys.argv[1]), sys.argv[2:] or ['good', 'legacy', 'init_failed', 'release_lost'])
