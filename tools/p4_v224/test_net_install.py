import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import net_install as install
import net_protection as guard
import board_state as board
import board_evidence


def added(before, n):
    log, values, fat = before
    tail = guard.audit.HEAD.unpack(values[guard.HEAD])[1]
    manifests = []
    fat = dict(fat)
    for i in range(n):
        rid = str(99000000000000 + i)
        key = rid.encode() + bytes(2)
        source = board_evidence.sha(board_evidence.sha(key[:15] + guard.audit.AUDIO_SHA.encode()) +
                                    struct.pack('<I', guard.audit.SIZE))
        auth = bytes([i + 1]) * 32
        for phase in range(4):
            row = guard.audit.ENTRY.pack(b'P4R1', key, tail, phase, 0,
                                          guard.audit.SIZE if phase else 0, source, auth, auth)
            log += row
            tail = board_evidence.sha(row)
        name = f'p4l224{i}.jsn'
        raw = json.dumps(dict(localFileId=rid, sha256=guard.audit.AUDIO_SHA, fileSize=guard.audit.SIZE,
                              partSize=4194304, originalFileName='p4large35.m4a')).encode()
        fat[name] = guard.sha(raw)
        manifests.append((name, raw, dict(guard.RECEIPT)))
    fat['p4recov.log'] = guard.sha(log)
    return (log, {**values, guard.HEAD: guard.audit.HEAD.pack(len(log)//160, tail)}, fat), manifests


def sectors(raw):
    buf = bytearray(8448 * 512)
    struct.pack_into('<HBHBHHBH', buf, 11, 512, 2, 2, 2, 512, 8448, 248, 17)
    buf[39:43] = b'\x6f\0\0\0'
    buf[510:512] = b'\x55\xaa'
    buf[36*512:36*512+11] = b'P4RECOV LOG'
    struct.pack_into('<HI', buf, 36*512+26, 2, len(raw))
    chain = (len(raw) + 1023) // 1024
    for base in (2, 19):
        for i in range(chain):
            struct.pack_into('<H', buf, base*512+(i+2)*2, i+3 if i+1 < chain else 0xffff)
    buf[68*512:68*512+len(raw)] = raw
    return buf, lambda i: bytes(buf[i*512:(i+1)*512])


class Protection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.before = guard.load_baseline()
        cls.refs = guard.package_refs()
        cls.maximum, cls.manifests = added(cls.before, 9)

    def test_historical_and_pairs(self):
        self.assertEqual(guard.historical_append(), 196)
        self.assertEqual({k: len(v['spans']) for k, v in self.refs.items()}, {'formal':26, 'restore':26})
        self.assertNotEqual(self.refs['formal']['pair'], self.refs['restore']['pair'])

    def test_append_and_restore_preserve_latest(self):
        self.assertEqual(len(self.before[0]), 31840)
        self.assertEqual(len(self.maximum[0]), 37600)
        self.assertEqual(guard.verify_append(self.before, self.maximum, self.manifests), 235)
        self.assertEqual(install.storage_check(self.maximum, self.maximum), 235)
        with self.assertRaises(ValueError):
            install.storage_check(self.maximum, self.before)
        with self.assertRaisesRegex(ValueError, 'capacity'):
            guard.verify_append(self.before, *added(self.before, 10))

    def test_reject_missing_receipt_and_bound_only(self):
        name, raw, receipt = self.manifests[0]
        for manifests in (self.manifests[:-1], [(name, raw, {'absent': True})] + self.manifests[1:]):
            with self.assertRaises(ValueError):
                guard.verify_append(self.before, self.maximum, manifests)
        log, values, fat = self.maximum
        bound_only = self.before[0] + log[len(self.before[0]):len(self.before[0])+160]
        head = guard.audit.HEAD.pack(len(bound_only)//160, board_evidence.sha(bound_only[-160:]))
        with self.assertRaisesRegex(ValueError, 'suffix'):
            guard.verify_append(self.before, (bound_only, {**values, guard.HEAD: head}, fat), self.manifests[:1])

    def test_reject_changed_settings_tail_and_fat(self):
        log, values, fat = self.maximum
        for state in ((log, {**values, b'altered': b'1'}, fat),
                      (log, {**values, guard.HEAD: bytes(36)}, fat),
                      (log, values, {**fat, 'extra.jsn': 'unapproved'})):
            with self.assertRaises(ValueError):
                install.storage_check(self.maximum, state)

    def test_fat_reader_limits_and_budget(self):
        raw = self.maximum[0]
        buf, reader = sectors(raw)
        with patch.object(board, 'page', side_effect=lambda cap, address: reader((address-0xbe0000)//512)):
            self.assertEqual(board.network_journal(None), raw)
            with self.assertRaisesRegex(ValueError, 'size'):
                board.journal(None)
        with self.assertRaisesRegex(ValueError, 'size'):
            board.read_journal_sectors(sectors(raw + b'x')[1], guard.NETWORK_JOURNAL_LIMIT)
        buf[19*512+4] ^= 1
        with self.assertRaisesRegex(ValueError, 'FAT copies differ'):
            board.read_journal_sectors(reader, guard.NETWORK_JOURNAL_LIMIT)
        buf, reader = sectors(self.before[0])
        self.assertEqual(board.read_journal_sectors(reader, 37600, reserve_bytes=37600, manifest_count=9), self.before[0])
        buf[36*512+32:68*512] = b'x' * (32*512-32)
        with self.assertRaisesRegex(ValueError, 'root slots'):
            board.read_journal_sectors(reader, 37600, reserve_bytes=37600, manifest_count=9)
        buf, reader = sectors(self.before[0])
        for base in (2, 19):
            for cluster in range(34, 4192):
                struct.pack_into('<H', buf, base*512 + cluster*2, 0xffff)
        with self.assertRaisesRegex(ValueError, 'data clusters'):
            board.read_journal_sectors(reader, 37600, reserve_bytes=37600, manifest_count=9)

    def test_single_end_and_double_write_sequences(self):
        for writes in (['ats'], ['uma'], ['ats', 'uma']):
            with self.subTest(writes=writes):
                self.exercise_install(writes)

    def exercise_install(self, writes):
        refs = self.refs
        prior_uma = guard.L201 / 'tmp/R5/uma-flash'
        local_sources = (guard.L177 / 'tmp/local-uart.tsv',
                         guard.L201 / 'tmp/R5/ordered/local-uart.tsv')
        with tempfile.TemporaryDirectory() as temp:
            space = Path(temp) / 'once'
            evidence = Path(temp) / 'evidence'
            space.mkdir()
            evidence.mkdir()
            before = self.maximum
            approval = dict(pair='restore', initial_pair='formal', packages=list(refs['restore']['pair']),
                            writes=writes, approved=True, attempt='fixture', pre_install_tid=123,
                            operator_release_sha256='a'*64, remaining_samples=0)
            tick = 100
            last_accepted = 0

            def write(name, data):
                (evidence / name).write_text(json.dumps(data), encoding='ascii')

            def send(stage, approved=approval, reuse_time=False, replay_start=False):
                nonlocal tick, last_accepted
                tick += 100
                write('timeline.json', dict(event_ns=last_accepted if reuse_time else tick,
                                            start_ns=last_accepted if replay_start else tick-50))
                receipt = install.advance(space, refs, approved, stage, evidence, before)
                last_accepted = receipt['event_ns']
                return receipt

            first_intent = writes[0] + '-intent'
            with self.assertRaisesRegex(ValueError, 'wrong pair'):
                send(first_intent, dict(approval, packages=list(reversed(approval['packages']))))
            with self.assertRaises(FileNotFoundError):
                send(first_intent)
            write('admission.json', dict(bench_exclusive=True, no_pending_action=True, identity_verified=True,
                                         network_capacity_bytes=len(before[0]), fat_capacity_verified=True))
            write('readback.json', dict(app_samples=3, parameter_pages=2, nvram_reads=2, both_fats_verified=True))
            with patch.object(install, 'snapshot', return_value=before):
                for index, end in enumerate(writes):
                    prefix = end + '-post-'
                    send(end + '-intent')
                    with self.assertRaisesRegex(ValueError, 'existing'):
                        send(end + '-intent')
                    if end == 'ats':
                        prior_ats = guard.L182 / 'tmp/ats-flash'
                        for name in ('COM4.log', 'firmware.sha256'):
                            (evidence / name).write_bytes((prior_ats / name).read_bytes())
                        (evidence / 'writer.log').write_bytes(b'EXIT=0')
                    else:
                        for target, source in (('adownload.log', 'adownload.log'), ('writer.log', 'session.log')):
                            (evidence / target).write_bytes((prior_uma / source).read_bytes())
                        (evidence / 'package.sha256').write_text(approval['packages'][1], encoding='ascii')
                    send(end + '-written')
                    if index:
                        with self.assertRaisesRegex(ValueError, 'out-of-order'):
                            send(prefix + 'local-verified')
                    if end == 'ats' and len(writes) == 2:
                        with self.assertRaisesRegex(ValueError, 'out-of-order'):
                            send('uma-intent')
                    with self.assertRaisesRegex(ValueError, 'out-of-order'):
                        send(prefix + 'uma-ready')
                    version = refs['restore' if 'ats' in writes else 'formal']['version']
                    boot = f'{version} fs (/NOR:) init success spi2_rc=0'.encode()
                    (evidence / 'ats-boot.log').write_bytes(boot)
                    write('startup.json', dict(msc_ejected=True, nor_remounted=True, bluetooth_ready=True))
                    if index:
                        with self.assertRaisesRegex(ValueError, 'startup capture already used'):
                            send(prefix + 'ats-ready')
                        (evidence / 'ats-boot.log').write_bytes(boot + b' fresh')
                    send(prefix + 'ats-ready')
                    source = guard.L165 / 'tmp/uma-flash' if end == 'ats' else prior_uma
                    (evidence / 'COM6.log').write_bytes((source / 'COM6.log').read_bytes())
                    write('startup.json', dict(usb='rom', model='UMA503-V7', independent_restart=True))
                    with self.assertRaisesRegex(ValueError, 'independent start'):
                        send(prefix + 'uma-ready')
                    with self.assertRaisesRegex(ValueError, 'out-of-order'):
                        send(prefix + 'local-intent')
                    write('startup.json', dict(usb='normal', model='UMA503-V7', independent_restart=True))
                    with self.assertRaisesRegex(ValueError, 'new startup'):
                        send(prefix + 'uma-ready', replay_start=True)
                    send(prefix + 'uma-ready')
                    if end == 'ats' and len(writes) == 2:
                        with self.assertRaisesRegex(ValueError, 'out-of-order'):
                            send('uma-intent')
                    send(prefix + 'local-intent')
                    if index:
                        with self.assertRaisesRegex(ValueError, 'previous stage'):
                            send(prefix + 'local-verified', reuse_time=True)
                        with self.assertRaisesRegex(ValueError, 'stale'):
                            send(prefix + 'local-verified')
                        self.local_capture(evidence, local_sources[0], tick)
                        tick += 100000
                        with self.assertRaisesRegex(ValueError, 'stale'):
                            send(prefix + 'local-verified')
                    self.local_capture(evidence, local_sources[index], tick)
                    tick += 100000
                    receipt = send(prefix + 'local-verified')
                    self.assertEqual(receipt['records'], 235)
                    self.assertEqual(receipt['installation_complete'], index == len(writes)-1)

    @staticmethod
    def local_capture(evidence, source, tick):
        rows = []
        for pos, line in enumerate(source.read_bytes().splitlines(keepends=True), tick+1):
            rows.append(str(pos).encode() + bytes((9,)) + line.split(bytes((9,)), 1)[1])
        (evidence / 'local-uart.tsv').write_bytes(b''.join(rows))


if __name__ == '__main__':
    unittest.main()
