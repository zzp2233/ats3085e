"""Only an offline, byte-offset oracle. No SPI encoding or modem calls."""
import zlib,collections,struct
from build import E
class Queue:
    def __init__(self,cap):
        self.cap=cap
        self.epoch=0
        self.reset()
    def reset(self):
        self.epoch+=1
        self.sent=0
        self.accepted=0
        self.ring=bytearray()
        self.prev=collections.deque(maxlen=32)
        self.closed=False
    def push(self,epoch,offset,data,check):
        if self.closed or epoch!=self.epoch:return 'STALE'
        if zlib.crc32(data)!=check:return 'CRC'
        if offset<self.accepted:
            return 'DUP' if (offset,data) in self.prev else 'CONFLICT'
        if offset!=self.accepted or not data:return 'GAP'
        if len(data)>self.cap-len(self.ring):return 'BUSY'
        self.ring+=data
        self.prev.append((offset,data))
        self.accepted+=len(data)
        return 'ACK'
    def drain(self,count):
        if not count:return b''
        part=self.ring[:count]
        self.sent+=len(part)
        del self.ring[:count]
        assert self.accepted-self.sent==len(self.ring)<=self.cap
        return bytes(part)
    def cancel(self):
        self.closed=True
        self.ring.clear()
        self.prev.clear()
def test():
    q=Queue(960);b=b'z'*480
    def op(e,i,s=b):return q.push(e,i,s,zlib.crc32(s))
    assert q.push(1,0,b,0)=='CRC' and q.accepted==0
    assert op(1,480)=='GAP' and op(1,0)=='ACK'
    assert op(1,0)=='DUP' and op(1,0,b'x')=='CONFLICT'
    assert op(1,480)=='ACK' and op(1,960)=='BUSY'
    assert q.drain(0)==b'' and len(q.drain(479))==479 and op(1,960)=='BUSY'
    assert q.drain(1)==b'z' and op(1,960)=='ACK'
    q.cancel()
    assert op(1,1440)=='STALE' and not q.ring
    q.reset()
    assert op(1,0)=='STALE' and op(2,0)=='ACK'
    print('CRC gap duplicate conflicting duplicate short write EAGAIN full cancel epoch PASS')
    # Synthetic byte counts only. No TLS implementation.
    for n in (3400018,3419080,16384):
        q.reset()
        data=(bytes(range(251))*((n+250)//251))[:n]
        out=bytearray()
        for i in range(0,n,480):
            block=data[i:i+480]
            while op(q.epoch,i,block)=='BUSY':out+=q.drain(137)
            assert op(q.epoch,i,block)=='DUP'
            out+=q.drain(31)
        while q.ring:out+=q.drain(53)
        assert out==data and q.sent==q.accepted==n
        print(n,'partial drain, ACK replay, ordered byte equality PASS')
if __name__=='__main__':test()
