"""Test the host recovery-log reader at the former 16 KiB boundary."""
import struct
import unittest
from unittest.mock import patch

import board_state as board


class JournalTests(unittest.TestCase):
    def read(self, length, fault=None):
        image = bytearray(8448*512)
        struct.pack_into('<HBHBHHBH', image, 11, 512,2,2,2,512,8448,248,17)
        image[39:43] = b'\x6f\0\0\0'
        image[510:512] = b'\x55\xaa'
        root = 36*512
        image[root:root+11] = b'P4RECOV LOG'
        struct.pack_into('<HI', image, root+26, 254, length)
        count = (length+1023)//1024
        expected = bytearray()
        for i in range(count):
            cluster = 254+i
            start = (68+2*(cluster-2))*512
            block = bytes([i])*1024
            image[start:start+1024] = block
            expected.extend(block)
            nxt = cluster+1 if i+1<count else 0xffff
            for base in (2,19):
                value = nxt
                if fault=='copy' and base==19 and i==2:
                    value = 0xfffe
                if fault=='loop' and i==2:
                    value = 254
                if fault=='tail' and i+1==count:
                    value = cluster+1
                struct.pack_into('<H', image, base*512+cluster*2, value)

        def page(cap, address):
            off = address-0xbe0000
            return bytes(image[off:off+512])

        with patch.object(board,'page',page):
            self.assertEqual(board.journal(None),expected[:length])

    def test_sizes(self):
        for n in (16160,16800,21920,board.JOURNAL_LIMIT):
            with self.subTest(size=n):
                self.read(n)

    def test_bounds(self):
        for n in (0,board.JOURNAL_LIMIT+1):
            with self.subTest(size=n), self.assertRaises(ValueError):
                self.read(n)

    def test_chain(self):
        for fault in ('copy','loop','tail'):
            with self.subTest(fault=fault), self.assertRaises(ValueError):
                self.read(16800,fault)


if __name__=='__main__':
    unittest.main()
