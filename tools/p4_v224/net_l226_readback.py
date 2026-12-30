"""Protection capture helpers for L226. Caller must hold the bench lease."""
import json
from pathlib import Path

from net_l226_refs import guard
from model import require


def reference_pages(fw):
    app = (fw / 'ota_firmware/app.bin').read_bytes()
    param = (fw / 'bin/param.bin').read_bytes()
    offsets = (0, len(app)//1024*512, (len(app)-1)//512*512)
    require(len(set(offsets)) == 3 and len(param) == 1024, 'invalid ATS readback reference')
    return {**{0x24000+offset: app[offset:offset+512] for offset in offsets},
            0x1000: param[:512], 0x1200: param[512:]}


def verify_pages(folder, fw):
    for address, expected in reference_pages(fw).items():
        observed = (folder / f'{address:06x}.bin').read_bytes()
        require(len(observed) == 512 and observed[:len(expected)] == expected,
                f'ATS APP or parameter mismatch at {address:#x}')


def capture(cap, storage, fw, folder, fat, samples, expected=None):
    for address in reference_pages(fw):
        with (folder / f'{address:06x}.bin').open('xb') as stream:
            stream.write(storage.page(cap, address))
    verify_pages(folder, fw)

    # Archive both complete reads, in addition to the existing NVRAM parser checks.
    reads = [b''.join(storage.page(cap, addr) for addr in range(0x1ee000, 0x1f0000, 512))
             for _ in range(2)]
    for name, raw in zip(('user.bin', 'user-second.bin'), reads):
        with (folder / name).open('xb') as stream:
            stream.write(raw)
    require(reads[0] == reads[1], 'NVRAM differs across two complete reads')
    values = guard.audit.effective_values(reads[0])
    # The signed directory inventory includes the current journal byte hash.
    size = len(expected[0]) if expected is not None else len(storage.network_journal(cap))
    budget = size + samples * 4 * guard.audit.ENTRY.size
    raw = storage.network_journal_preflight(cap, budget, samples)
    with (folder / 'journal.bin').open('xb') as stream:
        stream.write(raw)
    guard.audit.persist_once(folder / 'fat.json', fat)
    snapshot = (raw, values, fat)
    count = guard.verify_append(expected if expected is not None else snapshot, snapshot, [])
    cap.guard()
    guard.audit.persist_once(folder / 'readback.json', dict(app_samples=3, parameter_pages=2,
                            nvram_reads=2, both_fats_verified=True, network_capacity_bytes=budget,
                            journal_sha256=guard.sha(raw), records=count))
    return budget


def verify(folder: Path, fw, samples):
    verify_pages(folder, fw)
    nvram = (folder / 'user.bin').read_bytes()
    journal = (folder / 'journal.bin').read_bytes()
    require(len(nvram) == 8192 and (folder / 'user-second.bin').read_bytes() == nvram,
            'two matching raw NVRAM captures required')
    proof = json.loads((folder / 'readback.json').read_bytes())
    require(proof.get('journal_sha256') == guard.sha(journal) and
            proof.get('network_capacity_bytes') == len(journal) + samples * 4 * guard.audit.ENTRY.size,
            'protection proof does not match journal or capacity')


def evidence_hashes(folder, fw):
    names = ['journal.bin', 'user.bin', 'user-second.bin', 'fat.json', 'readback.json']
    names.extend(f'{address:06x}.bin' for address in reference_pages(fw))
    return {name: guard.digest(folder / name) for name in names}
