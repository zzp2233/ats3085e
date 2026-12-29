"""Compile the proposed diagnostic change in ATS scratch space against frozen R10 inputs."""
import hashlib
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
UMA = Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644')
APP = UMA/'startup/app_release'
HEADER = Path('startup/app_release/demo/spi_link_dma_circular.h')
INCLUDE = Path('tools/p4_v217/pair_trace.inc')
PATCH = HERE/'uma_pairtrace_timeout.patch'
TRACE = UMA/'.local/v217/l3111b/pairtrace'


def command(log, tool, suffix=''):
    line = next(line for line in log if tool in line and line.endswith(suffix))
    return shlex.split(line, posix=False)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify(work):
    env = dict(os.environ, TEMP=str(work), TMP=str(work), GIT_CEILING_DIRECTORIES=str(work.parent))

    def run(args, cwd):
        subprocess.run(args, cwd=cwd, env=env, check=True, stdout=subprocess.PIPE)

    overlay = (work/HEADER).parent
    overlay.mkdir(parents=True)
    (work/INCLUDE).parent.mkdir(parents=True)
    shutil.copyfile(APP/'demo/demo_spi.c', overlay/'demo_spi.c')
    obj = work/'demo_spi.o'
    for build in (TRACE, UMA/'.local/v217/live'):
        log = (build/'build.log').read_text(errors='replace').splitlines()
        cc = command(log, 'gcc.exe ', 'demo_spi.c')
        cc[cc.index('-o')+1] = str(obj)
        cc.insert(1, '-I'+str((work/INCLUDE).parent))
        for path in (HEADER, INCLUDE):
            (work/path).write_bytes(subprocess.check_output(
                ['git', 'show', 'fd2ceb1:'+path.as_posix()], cwd=UMA))
        run(['git', 'apply', '--check', str(PATCH)], work)
        for patched in (False, True):
            if patched:
                run(['git', 'apply', str(PATCH)], work)
            run(cc, overlay)
            if not patched:
                original = sha(obj)
            if build != TRACE:
                assert sha(obj) == original and b'Q217 PARTIAL' not in obj.read_bytes()
                print('LIVE', 'patched' if patched else 'original', 'demo_spi.o', sha(obj))
                continue
            # Reuse the SDK libraries. Only replace demo_spi.o in a local copy of demo.lib.
            lib = work/'demo.lib'
            shutil.copyfile(build/'demo/demo.lib', lib)
            run([command(log, 'arm-none-eabi-ar.exe ')[0], '-r', str(lib), str(obj)], work)
            elf, binary = work/'app.elf', work/'app.bin'
            ld = command(log, 'arm-none-eabi-ld.exe ')
            ld[ld.index('-o')+1] = str(elf)
            ld[ld.index('-Map')+1] = str(work/'app.map')
            ld[ld.index((build/'demo/demo.lib').as_posix())] = str(lib)
            run(ld, APP)
            run([command(log, 'arm-none-eabi-objcopy.exe ')[0], '-O', 'binary', str(elf), str(binary)], work)
            assert (b'Q217 PARTIAL' in binary.read_bytes()) == patched
            expected = (('379f5ae2b9144fc7660701161c3a57c17142bc0bb15f0becd99b75c8799586b0',
                         '866b0fbe1aa367f0a4ba627c8b9715684ecbdc049f21fa81eef59b4ef755d801') if patched else
                        ('ce20178e606699fefb30f0465391d368baf307ccebf49152a003555795e42699',
                         '49f8e19f834a7ccde5ed3318aa68de5be45929d95c84acd1b03fc54046801226'))
            print('PAIR_TRACE', 'patched' if patched else 'original', 'ELF', sha(elf), 'BIN', sha(binary))
            assert (sha(elf), sha(binary)) == expected


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('assertions required')
    with tempfile.TemporaryDirectory(dir=HERE.parents[1]/'.local/v220') as tmp:
        verify(Path(tmp))
