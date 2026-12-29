"""Drive L90 until its first DMA completion poll, with ATS L89 and offline TLS."""
import argparse
from pathlib import Path
import struct

import ring_overlap_review as overlap
from ring_overlap_review import compact, live, b, m
from test_l25 import batch

v = m.v7


class Scheduler:
    before_dma = False
    early_calls = end_calls = short_calls = blocked_calls = 0
    special = ''

    def advance(self, pc, timeout=False):
        super().advance(pc,timeout)
        if self.suspended and self.index==4 and not timeout:
            # The READY hook saved the outgoing token. Let the linked ARM
            # continue up to the very first poll before giving ATS its clocks.
            self.before_dma = True
            count = self.tx
            super().advance(self.cpu.reg_read(v.PC))
            assert self.suspended and self.tx-count <= 1
            self.before_dma = False

    def hook(self, cpu, pc, size, name):
        if self.before_dma and name=='boundary219':
            self.suspended = True
            cpu.emu_stop()
            return
        if name!='send' or not self.running:
            return super().hook(cpu,pc,size,name)
        if self.before_dma:
            self.early_calls += 1
        elif self.index==3:
            self.end_calls += 1
        before, n = len(self.sink), cpu.reg_read(v.R+2)
        if self.special and (self.before_dma or self.index==3):
            mode, self.special = self.special, ''
            self.tx += 1
            if mode == 'short':
                rc = min(13,n)
                self.sink.extend(cpu.mem_read(cpu.reg_read(v.R+1),rc))
            elif mode in ('again','error'):
                self.errno, rc = (11 if mode=='again' else 104), -1
            else:
                rc = 0 if mode=='zero' else n+1
            cpu.reg_write(v.R,rc & v.MASK)
            cpu.reg_write(v.PC,cpu.reg_read(v.LR))
        else:
            super().hook(cpu,pc,size,name)
        if self.before_dma or self.index==3:
            self.short_calls += 0 < len(self.sink)-before < n
            self.blocked_calls += len(self.sink)==before


class Peer(Scheduler,live.Peer):
    pass


class FullPeer(Scheduler,live.FullPeer):
    pass


class FastPeer(Scheduler,compact.FastReply):
    pass


class Upload(overlap.Upload):
    def block(self,raw):
        dev = self.board
        update = dev.suspended and dev.index==3
        before = len(dev.sink)
        result = super().block(raw)
        if update and len(dev.sink)>before:
            dev.source += self.peer.feed(bytes(dev.sink[before:]))
            if self.peer.sent and self.case in (*b.LOST_REPLY, 'reply_eof'):
                dev.eof = True
            if self.break_body and 0<self.peer.count<len(self.data):
                dev.fault = 'send'
        return result

    def report(self):
        report = super().report()
        dev = self.board
        report.update(ready_writes=dev.early_calls, end_writes=dev.end_calls,
                      deferred_short=dev.short_calls, deferred_blocked=dev.blocked_calls)
        if len(self.data)==b.ats.TOTAL:
            assert dev.early_calls
        return report


def control(op, seq):
    return m.request(1,op,seq)[:-4]+struct.pack('<I',compact.CAP)


GEN = 1^0x9e3779b9


def request(seq,off,n):
    q = m.request(1,m.ARM,seq,0,off,n)
    return m.frame(m.ARM,GEN,seq,1,q+control(m.FETCH,seq)+struct.pack('<I',0x02190001))


def step(dev, raw):
    assert dev.suspended
    for at in range(0,len(raw),512):
        dev.consume(bytes(raw[at:at+512]))
    dev.tick += 1
    dev.advance(dev.cpu.reg_read(v.PC))


def session(peer):
    dev = FullPeer(peer)
    rc, ans = dev.exchange(control(m.CAP,0))
    assert not rc and m.words(ans)[13]
    for _ in range(8):
        rc, ans = dev.exchange(control(m.OPEN,1))
        assert not rc
        if m.words(ans)[13]:
            return dev
    raise AssertionError('OPEN timeout')


def direct(peer, mode):
    dev = session(peer)
    first = bytes((i*37)&255 for i in range(4637))
    second = bytes((i*41)&255 for i in range(789))
    q = request(2,0,len(first))
    dev.start([q,q])
    assert dev.index==4 and not dev.tx
    step(dev,batch(GEN,first,0))
    assert dev.index==0 and not dev.tx
    a = m.words(compact.expand(dev.miso[152:280])[16:])
    assert (a[7],a[8],a[10])==(4637,0,4963)
    fetch = m.frame(m.FETCH,GEN,2,1,bytes(4))
    step(dev,fetch)
    assert dev.index==3 and not dev.tx
    if mode.startswith('end'):
        dev.special = mode[4:]
        step(dev,m.frame(102,GEN,2,1))
        assert dev.end_calls==1 and not dev.early_calls and not dev.special
        if mode=='end_error':
            assert dev.error and not dev.sink
        else:
            assert not dev.error
            before = bytes(dev.sink)
            calls = dev.tx
            dev.start([q,q])
            step(dev,batch(GEN,first,0))
            assert dev.index==0 and m.words(compact.expand(dev.miso[152:280])[16:])==a
            step(dev,fetch)
            step(dev,m.frame(102,GEN,2,1))
            assert not dev.error and dev.tx==calls and dev.sink==before
            rc, answer = dev.exchange(m.request(1,m.POLL,3))
            assert not rc and m.words(answer)[8]==4637 and dev.sink==first
    elif mode in ('duplicate','wrong_fetch','timeout','no_ready'):
        if mode=='timeout':
            dev.advance(dev.cpu.reg_read(v.PC),timeout=True)
        elif mode=='no_ready':
            dev.inject = 'ready'
            step(dev,request(3,len(first),len(second)))
            assert dev.error==-222
        else:
            step(dev,q if mode=='duplicate' else fetch)
        assert dev.error and not dev.tx
    else:
        forced = {'error_timeout':-216,'error_guard':-209,'error_boundary':-203}
        dev.special = 'error' if mode in forced else mode if mode in ('again','short','error','zero','over') else ''
        step(dev,request(3,len(first),len(second)))
        assert dev.index==4 and dev.suspended and dev.early_calls==1
        assert not dev.special and dev.tx==1
        prefix = 0 if mode in forced or mode in ('again','error','zero','over') else 13 if mode=='short' else 4637
        assert dev.sink==first[:prefix]
        assert dev.live and dev.scratch and not dev.closes
        data = batch(GEN,second,len(first))
        if mode=='corrupt':
            data[16] ^= 1
        if mode in forced:
            dev.inject = mode.split('_')[1]
        if mode in ('no_clocks','error_timeout'):
            dev.advance(dev.cpu.reg_read(v.PC),timeout=True)
        else:
            step(dev,data)
        if mode in forced:
            assert dev.error==forced[mode] and not dev.sink
        elif mode in ('error','zero','over','corrupt','no_clocks'):
            assert dev.error and dev.sink==first[:prefix]
        else:
            assert not dev.error and dev.sink==first+second
            step(dev,m.frame(m.FETCH,GEN,3,1,bytes(4)))
            step(dev,m.frame(102,GEN,3,1))
            assert not dev.error
    if dev.live:
        dev.call('stop217')
    assert not dev.live and not dev.scratch and dev.sockets==dev.closes and dev.frees==dev.allocs
    print('PASS',mode, 'peer_rc',dev.error, 'SDK writes',dev.tx,'accepted',len(dev.sink),flush=True)


def exercise(model,peer):
    elf, image = live.inspect(model,peer_dir=peer)
    for mode in ('normal','again','short','error','zero','over','duplicate','wrong_fetch',
                 'timeout','corrupt','no_clocks','end','end_short','end_again','end_error',
                 'no_ready','error_timeout','error_guard','error_boundary'):
        direct(image,mode)


def main(out, mode):
    model, peer = out.parent/'l89', out/'release_peer'
    assert b.SHA((model/'model/zephyr/zephyr.elf').read_bytes())=='d271c7f2ac99abb3a34148c11157e3270dad32da46db25716e929f678f9ead82'
    assert 'P4_V219_TX_OVERLAP=1' in (peer/'command.txt').read_text().split()
    compact.Upload = live.Upload = Upload
    compact.FastReply = FastPeer
    live.Peer, live.FullPeer = Peer, FullPeer
    live.CAP, live.mismatch = compact.CAP, compact.mismatch
    if mode=='compact':
        compact.malformed(model,peer)
    elif mode in ('schedule','deferred'):
        exercise(model,peer)
    else:
        live.main(model,mode,peer_dir=peer)
    print('PASS', mode, out.name.upper(),'L89 ATS, offline network and DMA')


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    parser.add_argument('mode', choices=('smoke','mismatch','faults','full','eof','pressure',
                                         'physical','transport','deadlines','compact','schedule','deferred'))
    args = parser.parse_args()
    if not __debug__:
        parser.error('assertions required')
    main(args.out.resolve(), args.mode)
