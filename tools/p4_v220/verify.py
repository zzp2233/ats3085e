"""Offline ARM fault cases using independent server progress and cold-start local storage."""
import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools/p4_v217'))
import business as b
import handoff

sys.modules['emulate'] = b.m.v7
from pair_live217 import LivePeer

b.m.Board = LivePeer
b.ID = '20261228000220'


class Device(b.W52):
    def __init__(self, elf, ctx, ca, case, peer, volume, size=8193):
        super().__init__(elf, ctx, ca, case, size, peer)
        self.volume = volume
        self.files = {}
        self.partial = self.short_map = self.wrong_session = self.processing = False
        self.covered = len(self.data)-1
        self.timeout_opens = 0
        self.offline_init = self.break_body = self.drop_after_first = False
        self.torn_write = False
        self.legacy_bytes = []
        self.lose_legacy_reply = self.fail_anchor = False
        self.trampoline = b.BASE+0x780
        self.u.mem_write(self.trampoline, b'\x70\x47')
        self.u.hook_add(b.ats.UC_HOOK_CODE, self.legacy_read_done, begin=self.trampoline,
                        end=self.trampoline)
        for name in ('fs_open', 'fs_close', 'fs_seek', 'fs_read', 'fs_write', 'fs_sync', 'fs_tell',
                     'nvram_config_get', 'nvram_config_set'):
            if name not in self.s:
                continue  # baseline ELF may omit unused storage functions
            pc = self.s[name]
            self.u.hook_add(b.ats.UC_HOOK_CODE, self.disk, name, begin=pc, end=pc)

    def disk(self, u, pc, size, name):
        a, p, n = (u.reg_read(r) for r in b.R[:3])
        rc = 0
        if name.startswith('nvram_config_'):
            assert self.string(a,64) == 'P4_RECOVERY_HEAD'
            key = self.volume / 'head.nv'
            if name == 'nvram_config_set':
                if self.fail_anchor and self.inits:
                    rc = -5
                else:
                    key.write_bytes(u.mem_read(p,n))
            elif key.exists():
                value = key.read_bytes()[:n]
                u.mem_write(p,value)
                rc = len(value)
            else:
                rc = -2
        elif name == 'fs_open':
            path = self.string(p, 64)
            assert path.startswith('/NOR:/') and '/' not in path[6:]
            f = self.volume / path[6:]
            try:
                self.files[a] = f.open('r+b' if f.exists() or not n & 16 else 'x+b')
            except FileNotFoundError:
                rc = -2
        else:
            f = self.files[a]
            if name == 'fs_close':
                f.close()
                del self.files[a]
            elif name == 'fs_seek':
                f.seek(p, n)
            elif name == 'fs_tell':
                rc = f.tell()
            elif name == 'fs_sync':
                f.flush()
            elif name == 'fs_read':
                data = f.read(n)
                if data:
                    u.mem_write(p, data)
                rc = len(data)
            elif name == 'fs_write':
                if self.torn_write and self.inits:
                    rc = f.write(u.mem_read(p, n // 2))
                    self.torn_write = False
                else:
                    rc = f.write(u.mem_read(p, n))
        u.reg_write(b.R[0], rc & 0xffffffff)
        u.reg_write(b.UC_ARM_REG_PC, u.reg_read(b.UC_ARM_REG_LR))

    def begin(self):
        super().begin()
        if self.timeout_opens >= self.puts:
            self.board.waits = 100000

    def dispatch(self, pair, slots=None):
        token = super().dispatch(pair, slots)
        if self.break_body and 0 < self.peer.count < len(self.data):
            self.board.fault = 'send'
        return token

    def hook(self, u, pc, size, op):
        if op == 'z_impl_k_sleep' and self.bus and self.timeout_opens >= self.puts:
            self.tick += 12000
        if op == 'legacy' and u.reg_read(b.R[3]):
            ctx, read, length = self.words_at(u.reg_read(b.R[3]), 3)
            assert read == self.s['part_read'] | 1 and length <= 8193
            self.legacy_context = u.context_save()
            self.legacy_length = length
            for reg,val in zip(b.R,(ctx,0,b.BASE+0xd000,length)):
                u.reg_write(reg,val)
            u.reg_write(b.UC_ARM_REG_LR,self.trampoline | 1)
            u.reg_write(b.UC_ARM_REG_PC,read)
            return
        if op == 'legacy' and not u.reg_read(b.R[3]) and self.offline_init:
            self.inits += 1
            u.reg_write(b.R[0], -1001 & 0xffffffff)
            u.reg_write(b.UC_ARM_REG_PC, u.reg_read(b.UC_ARM_REG_LR))
            return
        return super().hook(u, pc, size, op)

    def legacy_read_done(self, u, pc, size, unused):
        assert not u.reg_read(b.R[0])
        data = bytes(u.mem_read(b.BASE+0xd000,self.legacy_length))
        start = self.parts[self.index]
        assert data == self.data[start:start+self.legacy_length]
        self.legacy_bytes.append((start,len(data),b.SHA(data)))
        u.context_restore(self.legacy_context)
        got,http = self.words_at(u.reg_read(b.UC_ARM_REG_SP)+12,2)
        super().hook(u,pc,size,'legacy')
        if self.lose_legacy_reply:
            u.mem_write(got,b.pack(0))
            u.mem_write(http,b.pack(0))
            u.reg_write(b.R[0],-1001 & 0xffffffff)
            self.index -= 1

    def post(self, spec, body):
        raw = super().post(spec, body)
        if self.drop_after_first and self.inits == 2:
            return None
        if raw is None:
            return raw
        msg = json.loads(raw)
        res = msg['result']
        if self.processing and self.completes:
            res['syncStatus'] = 'SYNCING'
        if self.partial and self.inits > 1:
            res.update(uploadedBytes=self.covered, contiguousUploadedBytes=self.covered)
            res['pendingParts'][0].update(partNumber=2, offset=self.covered, length=len(self.data)-self.covered)
        if self.short_map and res['pendingParts']:
            res['pendingParts'][0]['length'] -= 1
        if self.wrong_session:
            res['syncSessionId'] = 'unrelated'
        return json.dumps(msg).encode()

    def execute(self):
        rc = self.call('p4_v217_upload', b.WORK, b.ats.SPEC, b.ats.RECORD, b.IO)
        assert not self.bus and not self.board.live and not self.files
        return rc, self.puts, self.legacy, self.inits, self.completes


def verify(elf, peer, baseline=False, full=False):
    with tempfile.TemporaryDirectory(dir=ROOT/'.local/v220') as tmp:
        root = Path(tmp)
        ctx, ca = b.fixture(root, 'RSA', chain=True)
        if full:
            d = Device(elf,ctx,ca,'full',peer,root,b.ats.TOTAL)
            d.run(b.CASES['full'])
            assert not d.files
            print('PASS guarded 3393986-byte full ARM upload')
            return
        def fresh(case, group):
            folder = root / group
            folder.mkdir(exist_ok=True)
            return Device(elf, ctx, ca, case, peer, folder)
        first = fresh('lost_pending', 'restart')
        assert first.execute() == (-1009,1,0,2,0)
        assert first.proofs == [(0,len(first.data),b.SHA(first.data))]
        reboot = fresh('legacy', 'restart')
        result = reboot.execute()
        print('cold restart, same ID via default route', result, flush=True)
        complete = fresh('complete_lost', 'processing')
        complete.processing = True
        comp = complete.execute()
        print('COMPLETE accepted but still processing', comp, flush=True)
        if baseline:
            assert result[2] == 1 and comp[4] > 1
            print('RED reproduced duplicate payload and duplicate COMPLETE')
            return
        assert result == (-1009,0,0,1,0)
        assert comp == (-1009,1,0,3,1)
        def check(d, expected):
            actual = d.execute()
            print(d.volume.name, d.case, actual, 'payload', d.proofs or d.legacy_bytes, flush=True)
            assert actual == expected, (actual, expected, d.events)
            assert d.board.allocs == d.board.frees
            return d

        for route in ('good', 'legacy'):
            d = check(fresh(route, route), (0,int(route=='good'),int(route=='legacy'),2,1))
            assert (d.proofs or d.legacy_bytes) == [(0,len(d.data),b.SHA(d.data))]
            check(fresh('done',route), (0,0,0,1,0))
        d = fresh('legacy','reverse')
        d.lose_legacy_reply = True
        check(d, (-1009,0,1,2,0))
        check(fresh('good','reverse'), (-1009,0,0,1,0))
        check(fresh('reconcile_full','reverse'), (0,0,0,1,1))
        check(fresh('lost','credited'), (0,1,0,2,1))
        check(fresh('complete_lost','complete'), (0,1,0,3,1))
        check(fresh('reconcile_full','processing'), (-1009,0,0,1,0))
        check(fresh('reconcile_done','processing'), (0,0,0,1,0))

        partial = fresh('lost_pending','one-byte')
        partial.partial = True
        check(partial, (-1009,1,0,2,0))
        single = fresh('lost_pending','one-received')
        single.partial = True
        single.covered = 1
        check(single, (-1009,1,0,2,0))
        # Authority subsequently confirms only the first size-1 bytes.
        d = fresh('offset','one-byte')
        d.parts = [0,len(d.data)-1,len(d.data)]
        check(d, (-1009,0,0,1,0))
        for group, split in [('ranges',37), ('last-byte',8192)]:
            writer = fresh('multi',group)
            writer.parts = [0,split,len(writer.data)]
            writer.drop_after_first = True
            check(writer, (-1002,1,0,2,0))
            # Preserve the server's actual credited part index while discarding
            # the whole W52/UMA emulator and the in-memory session state.
            resumed = fresh('multi',group)
            resumed.parts = list(writer.parts)
            resumed.index = writer.index
            assert resumed.index == 1
            check(resumed, (0,1,0,2,1))
            assert writer.proofs + resumed.proofs == [
                (0,split,b.SHA(writer.data[:split])),
                (split,len(writer.data)-split,b.SHA(writer.data[split:]))]

        bad = fresh('good','restart')
        bad.data = bytes([bad.data[0]^1])+bad.data[1:]
        bad.u.mem_write(b.BASE+0x3500+4*128, b.SHA(bad.data).encode()+bytes(1))
        check(bad, (-1003,0,0,0,0))
        d = fresh('done','restart')
        d.wrong_session = True
        check(d, (-1004,0,0,1,0))
        check(fresh('reconcile_pending','restart'), (-1009,0,0,1,0))
        closed = check(fresh('close_error','close'), (-1010,1,0,1,0))
        assert closed.execute() == (-1010,1,0,1,0)  # same boot, counts do not advance
        check(fresh('legacy','close'), (-1009,0,0,1,0))
        check(fresh('lost_init','unknown'), (-1002,1,0,2,0))
        d = fresh('good','mid-body')
        d.break_body = True
        out = d.execute()
        print('mid-body',out,d.proofs,flush=True)
        assert out[0] and out[1:3] == (1,0)
        assert 0 < d.proofs[0][1] < len(d.data)
        check(fresh('legacy','mid-body'), (-1009,0,0,1,0))
        check(fresh('connect','failed-open'), (-1002,1,0,1,0))
        d = fresh('good','safe-timeout')
        d.timeout_opens = 1
        check(d, (0,2,0,3,1))
        assert d.proofs == [(0,0,b.SHA(b'')),(0,len(d.data),b.SHA(d.data))]
        d = fresh('good','open-budget')
        d.timeout_opens = 1000
        out = d.execute()
        print('continuous OPEN timeout',out,flush=True)
        assert out[0] == -1006 and 1 < d.puts < 128 and not d.legacy and not d.completes
        assert all(n == 0 for _,n,_ in d.proofs) and d.board.allocs == d.board.frees
        d = fresh('good','offline')
        d.offline_init = True
        out = d.execute()
        assert out[0] == -1006 and out[1:3] == (0,0) and 1 < d.inits <= 128
        assert any(e[0]=='NETWORK_LIMIT' for e in d.events)
        print('sustained offline',out,flush=True)
        d = fresh('good','torn')
        d.torn_write = True
        check(d, (-1007,0,0,1,0))
        check(fresh('legacy','torn'), (-1007,0,0,0,0))
        d = fresh('good','anchor-failed')
        d.fail_anchor = True
        check(d, (-1007,0,0,1,0))
        check(fresh('legacy','anchor-failed'), (-1007,0,0,0,0))
        d = fresh('good','incomplete-map')
        d.short_map = True
        check(d, (-1004,0,0,1,0))
        check(fresh('uploaded','unbound-historical'), (-1009,0,0,1,0))
        # Exercise actual legacy READ/ABORT handoff on the guarded build too.
        class Handoff(handoff.Handoff, Device):
            pass
        b.m.Board = handoff.Peer
        for name in ('init_failed','release_lost'):
            folder = root / name
            folder.mkdir()
            h = Handoff(elf,ctx,ca,name,peer,folder)
            check(h, (-1002,0,0,1,0))
            assert not h.blocks and not h.board.sockets
        b.m.Board = LivePeer
        # Missing directory entry, same-sized stale contents, and missing
        # independent head must all fail before any request.
        path = root/'restart/P4RECOV.LOG'
        journal = path.read_bytes()
        path.unlink()
        check(fresh('legacy','restart'), (-1007,0,0,0,0))
        path.write_bytes(journal[:-1]+bytes([journal[-1]^1]))
        check(fresh('legacy','restart'), (-1007,0,0,0,0))
        path.write_bytes(journal)
        (root/'restart/head.nv').unlink()
        check(fresh('legacy','restart'), (-1007,0,0,0,0))
        print('PASS offline cold-restart and ambiguity matrix')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('elf', type=Path)
    parser.add_argument('peer', type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--baseline', action='store_true')
    group.add_argument('--full', action='store_true')
    args = parser.parse_args()
    assert __debug__
    verify(args.elf, args.peer, args.baseline, args.full)
