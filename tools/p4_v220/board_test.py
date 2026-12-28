"""Desktop regression checks. All journal/reentry inputs below are synthetic."""
import json
import struct
import tempfile
import unittest
from pathlib import Path

import board_install
from board_state import crc8, valid_values
from board_accept import config_values, sdfs_files
from board_ota import FW
from board_evidence import AUDIO_SHA, ENTRY, HEAD, SIZE, audit_journal, check_command, claim_command, completed_pair, receipts, sha
from board_prepare import ARC, OLD, REF, REF_SHA, bind
from board_vendor import DIGESTS, check_writer, payloads
from board_stage import LOCAL


class Desktop(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ARC)
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        clip = OLD / 'L31_13/tmp/L31_13_accept_20261228_220147_554988/COM4_excerpt.tsv'
        rows = receipts(clip)
        rid = check_command(rows, False)
        self.rid = '00000000000000'
        self.first = [s.replace(rid, self.rid) for s in rows]
        self.second = self.first[:4] + [self.first[-4].replace('done=0', 'done=1')] + self.first[-2:]
        key = self.rid.encode() + bytes(2)
        source = sha(sha(key[:15] + AUDIO_SHA.encode()) + struct.pack('<I', SIZE))
        self.log = b''
        prev = bytes(32)
        for phase in range(4):
            entry = ENTRY.pack(b'P4R1', key, prev, phase, 0, SIZE if phase else 0,
                               source, sha(b'session') if phase else bytes(32), sha(b'upload') if phase else bytes(32))
            self.log += entry
            prev = sha(entry)
        self.head = HEAD.pack(4, prev)

    def test_done_pair(self):
        for name, rows in [('first', self.first), ('second', self.second)]:
            (self.tmp / name).write_text(''.join(f'{i}\t{row}\n' for i, row in enumerate(rows)))
        (self.tmp / 'manifest').write_text(json.dumps(dict(localFileId=self.rid, sha256=AUDIO_SHA,
                                                           fileSize=SIZE, partSize=4194304)))
        for name, data in [('before_log', self.log), ('after_log', self.log),
                           ('before_head', self.head), ('after_head', self.head)]:
            (self.tmp / name).write_bytes(data)
        paths = [self.tmp / name for name in 'first second manifest before_log before_head after_log after_head'.split()]
        completed_pair(*paths)
        paths[-1].write_bytes(bytes(36))
        with self.assertRaises(ValueError):
            completed_pair(*paths)

    def test_reentry_stops(self):
        for rows in [self.second[:-1], self.second[:-2] + [self.first[5]] + self.second[-2:],
                     self.second[:-2] + [self.first[-3]] + self.second[-2:],
                     self.second[:-1] + [self.second[-1].replace(self.rid, '1' * 14)],
                     [s.replace('PUT route=ATS_TLS', 'reconcile only') for s in self.second]]:
            with self.subTest(rows=len(rows)), self.assertRaises(ValueError):
                check_command(rows, True)
        with self.assertRaises(ValueError):
            check_command(self.first[:6] + self.first[5:], False)

    def test_default_route_keeps_exact_body_and_complete_counts(self):
        legacy = [x.replace('route=ATS_TLS', 'route=LEGACY') for x in self.first if not
                  x.startswith(('P4 STAGE PUT_REPLY ', 'P4 STAGE PUT_CLOSE_NOTIFY ',
                                'P4 STAGE PUT_RELEASE ', 'P4 STAGE PUT_HTTP '))]
        self.assertEqual(check_command(legacy, False, legacy=True), self.rid)
        with self.assertRaises(ValueError):
            check_command(legacy, False)
        for marker in ('P4 STAGE PUT code=', 'P4 STAGE COMPLETE code='):
            i = next(i for i, x in enumerate(legacy) if x.startswith(marker))
            with self.assertRaises(ValueError):
                check_command(legacy[:i] + legacy[i:i+1] + legacy[i:], False, legacy=True)

    def test_bound_only_rejects_delivery_intent(self):
        from board_init_recovery import bound
        row = self.log[:ENTRY.size]
        bound(row, HEAD.pack(1, sha(row)), self.rid)
        with self.assertRaises(ValueError):
            bound(self.log, self.head, self.rid)
        with self.assertRaises(ValueError):
            bound(row, HEAD.pack(1, bytes(32)), self.rid)

    def test_completed_query_has_no_put_or_complete(self):
        rows = [x.replace('PUT route=ATS_TLS', 'reconcile only') for x in self.second]
        self.assertEqual(check_command(rows, True, only_ledger=True), self.rid)
        with self.assertRaises(ValueError):
            check_command(rows[:-2] + ['P4 STAGE COMPLETE code=200 value=1'] + rows[-2:],
                          True, only_ledger=True)
        with self.assertRaises(ValueError):
            check_command(rows, False, only_ledger=True)

    def test_torn_chain(self):
        for data, head, rid in [(self.log[:-1], self.head, self.rid), (self.log, bytes(36), self.rid),
                                (bytes(ENTRY.size) + self.log[ENTRY.size:], self.head, self.rid),
                                (self.log, self.head, '1' * 14)]:
            with self.assertRaises(ValueError):
                audit_journal(data, head, rid)

    def test_once_even_after_failure(self):
        path = self.tmp / 'writer.lock'
        board_install.lock_once(path, 'test')
        with self.assertRaises(FileExistsError):
            board_install.lock_once(path, 'retry')
        self.assertEqual(path.read_text().strip(), 'test')

    def test_command_lock(self):
        manifest = self.tmp / 'p4test.jsn'
        manifest.write_text(json.dumps(dict(localFileId=self.rid, sha256=AUDIO_SHA, fileSize=SIZE,
                                            partSize=4194304, originalFileName='p4large35.m4a')))
        def claim(phase, boot, gate):
            return claim_command(self.tmp, phase, manifest, 'L1', 'a' * 64, boot * 64, gate * 64)
        with self.assertRaises(FileNotFoundError):
            claim('done-reentry', 'b', 'c')
        first = claim('first', 'b', 'c')
        self.assertEqual(first, 'app p4uploadfile /NOR:/p4large35.m4a /NOR:/p4test.jsn --ats-tls')
        with self.assertRaises(FileExistsError):
            claim('first', 'b', 'c')
        with self.assertRaises(ValueError):
            claim('done-reentry', 'b', 'c')
        self.assertEqual(claim('done-reentry', 'd', 'e'), first)
        with self.assertRaises(FileExistsError):
            claim('done-reentry', 'd', 'e')

    def test_user_region_active_values(self):
        page = bytearray(b'\xff' * 8192)
        hdr = bytearray(struct.pack('<4s6BH4x', b'NVSR', 255, 0, 1, 0, 2, 16, 4096))
        hdr[5] = crc8(hdr[6:])
        page[:16] = hdr
        name, value = b'test\0', bytes(range(36))
        raw = bytearray(struct.pack('<6BH', 0x49, 255, 0, (sum(name)&255)^0xa5, 0,
                                    len(name), len(value)) + name + value)
        raw[2] = crc8(raw[3:])
        page[16:16+len(raw)] = raw
        self.assertEqual(valid_values(bytes(page)), {b'test': value})
        page[18] ^= 1
        with self.assertRaises(ValueError):
            valid_values(bytes(page))

    def test_historical_image_cannot_bind(self):
        with self.assertRaises(ValueError):
            bind(OLD, REF, REF_SHA, REF_SHA)

    def test_exact_vendor_payload(self):
        images = payloads()
        self.assertEqual(len(images[0x400000]), 6254912)
        self.assertEqual(sha(images[0x1db000]).hex(), DIGESTS[0x1db000])
        self.assertNotEqual(sha((FW/'ota_firmware/sdfs.bin').read_bytes()).hex(), DIGESTS[0x1db000])

    def test_writer_matches_frozen_bytes_and_scope(self):
        images = payloads()
        log = (LOCAL/'vendor-final/COM4.log').read_bytes()
        check_writer(log, images)
        altered = dict(images)
        altered[0x24000] = images[0x24000][:-1] + bytes([images[0x24000][-1] ^ 1])
        with self.assertRaises(ValueError):
            check_writer(log, altered)
        for bad in (log.replace(b'erase start 0, size 4000', b'erase start 1ee000, size 2000'),
                    log.replace(b'write start 124000', b'write start 124200')):
            self.assertNotEqual(log, bad)
            with self.assertRaises(ValueError):
                check_writer(bad, images)

    def test_factory_policy_and_sdfs_directory(self):
        files = sdfs_files((FW/'ota_firmware/sdfs.bin').read_bytes())
        defaults = config_values(files[b'defcfg.bin'])
        self.assertEqual([defaults[3, i] for i in range(3)], [0, 1, 0])
        self.assertFalse(config_values(files[b'usrcfg.bin']))
        with self.assertRaises(ValueError):
            sdfs_files((FW/'ota_firmware/sdfs.bin').read_bytes()[:512])


if __name__ == '__main__':
    unittest.main(verbosity=2)
