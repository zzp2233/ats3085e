"""Pinned protected-pair and journal checks for the P4 B/C installers."""
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
ARC = ROOT / 'artifacts/board_test/V2/P4_V2_0'
UMA = Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644')
for directory in ('tools/p4_auto', 'tools/p4_v220', 'tools'):
    sys.path.append(str(ROOT / directory))
import local_accept as audit
from board_evidence import audit_journal
from model import digest, require

L182 = ARC / 'V2.0.29/L182'
L201 = ARC / 'V2.0.29/L201'
L165 = ARC / 'V2.0.23/L165'
L166 = ARC / 'V2.0.23/L166'
L177 = ARC / 'V2.0.24/L177'
HEAD = b'P4_RECOVERY_HEAD'
NETWORK_JOURNAL_LIMIT = (199 + 9 * 4) * audit.ENTRY.size
FORMAL = ('17106b2e6c3f2f377d19cf3105a6f54a5b3498a186598d5ff4163a3ca4ae1e7f',
          '10c85147fc8d564277a694e55b9c7880f3ec5f9cd74d5d44912ca8b45338fc6a')
RESTORE = ('ff24049d35ec67f4f4fc60e9f48b0d93e9af0032625ad1d68d7eba78f564ae46',
           '90ec9377ff1df2c7bf7c8dabcbcd66fde641c39f72812ad408bc2c6425dbfa2b')
L109_MARKER = b'V219R UMA LIVE L90 CAP=02190087 SINGLE TX_OVERLAP'
RECEIPT = dict(method='GET', status='00000', state='SYNC_SUCCESS', uploaded=audit.SIZE,
               continuous=audit.SIZE, absent=False)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def load_baseline():
    old = audit.Evidence(L182)
    prefix = 'protection/after-ats/'
    log = old.read(prefix+'journal.bin')
    values = audit.effective_values(old.read(prefix+'user.bin'))
    fat = old.obj(prefix+'fat.json')
    require(audit.journal_state(log, values)[0] == 199 and len(values) == 3 and len(fat) == 96
            and fat['p4recov.log'] == sha(log) and fat['p4large35.m4a'] == audit.AUDIO_SHA, 'L182 storage')
    summary = audit.Evidence(L201)
    report = summary.obj('REPORT.json')
    require(report['decision'] == 'accepted' and report['consecutive_passes'] == 5
            and tuple(pkg['sha256'] for pkg in report['inputs']['packages']) == RESTORE, 'L201 pair or result')
    evidence = audit.Evidence(L201, 'EVIDENCE_SHA256SUMS.txt')
    require(digest(L201/'EVIDENCE_SHA256SUMS.txt') == summary.pins['EVIDENCE_SHA256SUMS.txt'], 'L201 evidence index')
    r5 = 'tmp/R5/ordered/'
    require(evidence.read(r5+'after-journal.bin') == log
            and audit.effective_values(evidence.read(r5+'after-user.bin')) == values
            and evidence.obj(r5+'pre-local-fat.json') == fat, 'L201 latest protected state')
    local = audit.local_uart(evidence.read(r5+'local-uart.tsv'))
    require(local['tid'] == report['rounds'][-1]['local']['tid'], 'L201 local receipt')
    return log, values, fat


def verify_append(before, after, manifests):
    """Admit only documented complete, unique same-recording business suffixes.

    Each manifest item is (FAT filename, original bytes, independent terminal GET).
    The caller establishes receipt provenance before supplying any live suffix.
    """
    log, values, fat = before
    new_log, new_values, new_fat = after
    require(new_log.startswith(log) and len(new_log) <= NETWORK_JOURNAL_LIMIT,
            'protected prefix or network journal capacity')
    require(fat.get('p4recov.log') == sha(log) and fat.get('p4large35.m4a') == audit.AUDIO_SHA,
            'protected baseline FAT journal or recording mismatch')
    audit.journal_state(log, values)
    count, _ = audit.journal_state(new_log, new_values)
    require({k:v for k,v in new_values.items() if k != HEAD} == {k:v for k,v in values.items() if k != HEAD},
            'effective settings changed')
    suffix = list(audit.ENTRY.iter_unpack(new_log[len(log):]))
    expected = dict(fat, **{'p4recov.log':sha(new_log)})
    require(len(suffix) == 4*len(manifests), 'unexplained or pending journal suffix')
    known = {entry[1] for entry in audit.ENTRY.iter_unpack(log)}
    for index, (name, raw, ledger) in enumerate(manifests):
        require(re.fullmatch(r'p4[a-z0-9]{1,6}[.]jsn', name) and name not in expected and 0 < len(raw) <= 1024,
                'new manifest must fit one FAT 8.3 entry and one cluster')
        obj = json.loads(raw)
        rid = obj['localFileId']
        require(re.fullmatch(r'[0-9]{14}', rid) and obj['sha256'] == audit.AUDIO_SHA
                and obj['fileSize'] == audit.SIZE and obj['partSize'] == 4194304
                and obj['originalFileName'] == 'p4large35.m4a' and ledger == RECEIPT, 'new original-ID full receipt')
        key = rid.encode()+bytes(2)
        require(key not in known and all(row[1] == key for row in suffix[4*index:4*index+4]), 'reused or mismatched ID')
        audit_journal(new_log, new_values[HEAD], rid)
        known.add(key)
        expected[name] = sha(raw)
    require(new_fat == expected, 'FAT differs outside authorized additions')
    return count


def historical_append():
    origin = audit.Evidence(ARC/'V2.0.24/L178')
    start = (origin.read('tmp/resume-pre-upload-journal.bin'),
             audit.effective_values(origin.read('tmp/resume-pre-upload-user.bin')))
    end = (origin.read('tmp/post-journal.bin'), audit.effective_values(origin.read('tmp/post-user.bin')))
    fat = audit.Evidence(ARC/'V2.0.29/L182').obj('protection/after-ats/fat.json')
    for pen in range(178,182):
        fat.pop(f'p4224{pen}.jsn')
    fat['p4recov.log'] = sha(start[0])
    name = 'p4224178.jsn'
    raw = origin.read('tmp/'+name)
    require(sha(raw).encode() in origin.read('once.lock'), 'L178 intent binding')
    updated = dict(fat, **{'p4recov.log':sha(end[0]), name:sha(raw)})
    # FAT mapping for this exercise is reconstructed from the archived inventory.
    return verify_append((*start,fat), (*end,updated), [(name,raw,origin.obj('ledger.json'))])


class AtsReceipt:
    def __init__(self, plan, raw, spans, package_sha, firmware, log):
        self.values = {'ats-install.once.lock':package_sha.encode(), 'ats-written.pass':package_sha.encode(),
                       'tmp/ats-flash/firmware.sha256':firmware, 'tmp/ats-flash/COM4.log':raw,
                       'tmp/ats-install.log':log, 'tmp/plan-R2.json':plan, 'tmp/ats-write-actual.json':spans}

    def read(self, name):
        return self.values[name]

    def obj(self, name):
        return self.values[name]


def ats_receipt(plan, raw, spans, package_sha, version, firmware, log):
    result = audit.ats_receipt(AtsReceipt(plan,raw,spans,package_sha,firmware,log),version,package_sha)
    require(result['actual_operations'] == 26, 'expected 26 ATS operations')
    return result


def actual_spans(raw):
    from ats3085e_bench import ADFU_BANNER, WRITE_TERMINAL
    banner = ADFU_BANNER.search(raw)
    require(banner is not None and WRITE_TERMINAL in raw[banner.end():], 'ATS write terminal missing')
    writes = raw[banner.end():].split(WRITE_TERMINAL,1)[0]
    return [[op.decode(),int(addr,16),int(length,16)] for op,addr,length in
            re.findall(rb'(erase|write) start ([0-9a-fA-F]+), size ([0-9a-fA-F]+)',writes)]


def package_refs():
    from flash_boards import load_uma, verify_atf
    uma = load_uma(UMA)
    out = {}
    configs = (
        ('formal', FORMAL, ARC/'V2.0.23/L125', ARC/'V2.0.23/L125/tmp/ats/w52/_firmware',
         'V2.0.23/L109/P4_V2_0_V2.0.23_L109_DIAG_UMA503_R10_APP_ONLY.zip', L165,
         '457a5f29e2fc310b4f998f99cb87ee461b868a0978a0e4a5d4de282f88052311'),
        ('restore', RESTORE, ARC/'V2.0.20/L64', ROOT/'.local/resync01/w52/_firmware',
         'V2.0.17/live/P4_V2_0_V2.0.17_DIAG_UMA503_R10_LIVE_APP_ONLY.zip', L182,
         'cb54dcb027904985966e4af021c51e07990b344a717b16eef4ec458f20fe3c60'),
    )
    for name,pair,folder,fw,zip_relative,prior,plan_sha in configs:
        info = audit.Evidence(folder).obj('build.json')
        package = folder/info['package']
        zipped = UMA / ARC.relative_to(ROOT) / zip_relative
        require(info['sha256'] == digest(package) == pair[0] and info['storage_flags'] == [True,True,False]
                and package.name.endswith('_KEEP_NOR_KEEP_NVRAM.fw'), 'ATS protected package identity')
        verify_atf(package.read_bytes())
        for file,address in (('ota_firmware/app.bin',0x24000),('bin/param.bin',0x1000)):
            require(digest(fw/file) == info['payloads'][str(address)], 'ATS readback reference changed')
        app = uma.validate(zipped.read_bytes(),pair[1])
        markers = (*audit.UMA_MARKERS, L109_MARKER) if name=='formal' else audit.UMA_MARKERS
        require(all(marker in app for marker in markers), 'UMA APP identity or boot markers')
        plan_raw = (prior/'tmp/plan-R2.json').read_bytes()
        require(sha(plan_raw)==plan_sha, 'ATS archived plan changed')
        plan = json.loads(plan_raw)
        spans = audit.Evidence(prior).obj('tmp/ats-write-actual.json')
        if name=='formal':
            spans = spans['spans']
            require(spans==audit.Evidence(L177).obj('tmp/ats-write-actual.json'), 'L177 actual spans differ')
            require(audit.Evidence(L166).obj('formal-baseline.json')['uma_sha256']==pair[1], 'L166 UMA identity')
        writer = prior/'tmp/ats-flash'
        ats_receipt(plan,(writer/'COM4.log').read_bytes(),spans,pair[0],info['version'],
                    (writer/'firmware.sha256').read_bytes(), b'EXIT=0')
        install_prior = prior/'tmp/uma-flash' if name=='formal' else L201/'tmp/R5/uma-flash'
        uma.check_receipt((install_prior/'adownload.log').read_bytes(),'COM7')
        out[name] = dict(pair=pair,package=package,zip=zipped,fw=fw,version=info['version'],plan=plan,
                         spans=spans,markers=markers)
    return out
