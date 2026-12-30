import hashlib
import re
import statistics
import struct

from model import digest, is_sha, load, require


def verify(folder):
    manifest = folder / 'SHA256SUMS.txt'
    hashes = {}
    for row in manifest.read_text(encoding='utf-8-sig').splitlines():
        expected, name = row.split(maxsplit=1)
        path = (folder / name).resolve()
        require(path.is_relative_to(folder.resolve()) and name not in hashes and is_sha(expected),
                'invalid archive manifest entry')
        require(digest(path) == expected, 'archive digest mismatch: ' + name)
        hashes[name] = expected
    require(hashes, 'empty archive manifest')
    return hashes


def receipt_state(receipt, size):
    if not receipt or receipt.get('method') != 'GET':
        return 'missing-or-unknown'
    fields = tuple(receipt.get(key) for key in ('status','state','uploaded','continuous','absent'))
    if fields == ('00000','SYNC_SUCCESS',size,size,False):
        return 'complete'
    if fields == ('B0001',None,None,None,True):
        return 'absent'
    return 'partial-or-unknown'


def analyze(folder, config, slot):
    entry = config['slots'][slot - 1]
    pair = config[entry['pair']]
    try:
        hashes = verify(folder)

        def path(name):
            require(name in hashes, 'evidence not in manifest: ' + name)
            return folder / name

        def optional(name):
            return load(path(name)) if name in hashes else None

        manifest_sha = digest(folder/'SHA256SUMS.txt')
        if entry['type'] == 'restore':
            freeze = load(path('freeze-state.json'))
            ats = path('ats-written.pass').read_text().strip() == pair['ats']['sha256']
            log = path('tmp/uma-flash/session.log').read_bytes()
            download = path('tmp/uma-flash/adownload.log').read_bytes()
            intent = path('uma-install.once.lock').read_text()
            written = (b'SUCCEEDED: program "app" done' in log and b'"status" : "SUCCEEDED"' in download
                       and pair['uma']['sha256'] in intent)
            require(ats and written, 'write identity or terminal evidence missing')
            require(freeze['uma_rom'] > 0 and freeze['uma_normal'] == 0, 'unexpected restore evidence')
            return dict(status='written-boot-pending', ats_written=True, uma_written=True,
                        recorded_usb='ROM', recovery='verify-boot-read-only', freeze=freeze,
                        archive_manifest_sha256=manifest_sha)
        require(entry['type'] == 'upload', 'local acceptance requires local module evidence')
        cmp = load(path('comparison.json'))
        size = config['recording']['bytes']
        keys = ('slot','trace','arm','route','source_bytes','source_sha256','ats_sha256','uma_sha256')
        require(tuple(cmp[k] for k in keys) == (entry.get('archive_slot',slot), entry['trace'], 'B', 'ats-tls', size,
                    config['recording']['sha256'], pair['ats']['sha256'], pair['uma']['sha256']), 'slot identity mismatch')
        receipt = receipt_state(optional('ledger.json'), size)
        require(receipt_state(load(path('new-id-ledger.json')), size) == 'absent', 'admission GET missing')
        manifest = path(entry['manifest'])
        original = load(manifest)['localFileId']
        require(re.fullmatch(r'[0-9]{14}', original) and hashlib.sha256(original.encode()).hexdigest() == cmp['id_sha256']
                and digest(manifest) in path('once.lock').read_text(), 'original identity mismatch')
        chain = load(path('chain.json'))
        pre_name = 'tmp/resume-pre-upload-journal.bin'
        pre = path(pre_name if pre_name in hashes else 'tmp/pre-upload-journal.bin').read_bytes()
        post = path('tmp/post-journal.bin').read_bytes()
        require(post.startswith(pre) and len(pre) == chain['previous_records'] * 160
                and len(post) == chain['count'] * 160
                and all(chain[k] is True for k in ('head_valid','original_prefix_equal','other_user_values_equal')),
                'protected chain mismatch')
        phases = []
        for offset in range(len(pre),len(post),160):
            magic, key, link, phase, first, last = struct.unpack_from('<4s16s32sIII', post, offset)
            require(magic == b'P4R1' and key == original.encode() + bytes(2)
                    and link == hashlib.sha256(post[offset-160:offset]).digest(), 'invalid protected suffix')
            phases.append([phase, first, last])
        require(phases == chain['phases'], 'protected phases mismatch')
        resumed = 'tmp/upload-resume-uart.tsv' in hashes
        uart = path('tmp/upload-resume-uart.tsv' if resumed else 'tmp/upload-uart.tsv').read_bytes()
        events = path('events.tsv').read_bytes()
        require(re.findall(rb'P4 FILE begin id=(L[0-9]+)',events) == [folder.name.encode()],
                'dispatch identity or count mismatch')
        put = len(re.findall(rb'P4 STAGE PUT code=2[0-9]{2} ',events))
        complete = len(re.findall(rb'P4 STAGE COMPLETE code=2[0-9]{2} ',events))
        require((put,complete)==(cmp['put_count'],cmp['complete_count']), 'stage counts mismatch')
        terminal = [m[1] for line in events.splitlines() if (m := re.search(rb'P4 FILE result.* ret=(-?[0-9]+) (?:PASS|FAIL)',line))]
        require(len(terminal) == 1, 'terminal result missing or duplicated')
        rc = int(terminal[0])
        release = b'P4 STAGE PUT_RELEASE code=0 value=1' in uart
        if receipt == 'complete':
            require((put,complete,rc) == (1,1,0) and release and [x[0] for x in phases]==[0,1,2,3],
                    'completion lacks supporting evidence')
            status = 'complete'
        elif (receipt == 'absent' and (put,complete)==(0,0) and rc < 0 and phases == [[0,0,0]]
              and b'V218 B BODY0' not in events and b'P4 STAGE PUT_HTTP' not in events):
            status = 'failed-no-body'
        else:
            status = 'reconcile-original'
        handshake = ('failed' if b'SPI HTTPS TLS failed' in uart else 'ready'
                     if b'SPI HTTPS TLS ready method=POST' in uart else None)
        spi_faults = re.search(rb'SPI11 FAIL before_cleanup stage=RECEIVE ret=(-216)|SPI RX RECOVERY begin reason=(-217)',uart)
        return dict(status=status, receipt=receipt, put=put, complete=complete, terminal_rc=rc,
                    first_handshake=handshake, spi_first_fault=int(spi_faults[1] or spi_faults[2]) if spi_faults else None,
                    ats_wait_timeout=any(b'P423 ATS WAIT ' in line and line.rstrip().endswith(b'v=-116')
                                         for line in uart.splitlines()), resync=b'SPI RESYNC end' in uart,
                    chain_tail=chain['count'], release=release, windows=optional('windows.json'),
                    failure_timing=(optional('timing-detail.json') or {}).get('failure_windows_ms'),
                    scope=optional('scope-export.json'), trace=entry['trace'],
                    phase_rows=uart.count(b'P424 UMA TLS tid='),
                    stage_exit=int(path('tmp/upload-resume.exit' if resumed else 'tmp/upload.exit').read_text()),
                    archive_manifest_sha256=manifest_sha)
    except (OSError,ValueError,TypeError,KeyError,struct.error) as exc:
        return dict(status='evidence-incomplete', reason=str(exc))


def report(config, archive):
    rows = []
    for slot, entry in enumerate(config['slots'],1):
        folder = (archive / entry['archive']).resolve()
        require(folder.is_relative_to(archive.resolve()), 'evidence outside archive')
        rows.append(dict(slot=slot, archive=entry['archive'], **analyze(folder,config,slot)))
    statuses = ('complete','failed-no-body','written-boot-pending','evidence-incomplete','reconcile-original')
    groups = {}
    for trace in ('off','on'):
        uploads = [row for row, entry in zip(rows,config['slots'])
                   if entry['type']=='upload' and entry['trace']==trace]
        completed = [row for row in uploads if row['status']=='complete']
        windows = {}
        for name in ('first_init','body','total'):
            values = [(row.get('windows') or {}).get('host_ms',{}).get(name) for row in completed]
            present = [value for value in values if value is not None]
            windows[name] = (dict(samples=len(present), median=statistics.median(present),
                                  minimum=min(present), maximum=max(present)) if present else None)
        groups[trace] = dict(slots=len(uploads), completed=len(completed), windows_ms=windows)
    return dict(slots=rows, groups=groups,
                counts={key:sum(row['status']==key for row in rows) for key in statuses})
