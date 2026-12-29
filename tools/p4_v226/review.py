"""Audit L145's isolated 8 MHz builds and project the archived SPI budget."""
import argparse
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
UMA = Path('D:/UMA503/UMA503-V7_OPENCPU_OC_2025.03.14_1644')
CLOCK = Path('TAG_ZS3085E_241230/zephyr/soc/arm/actions/leopard/soc_clock.c')
DMA = Path('startup/app_release/demo/spi_link_dma_slave.h')
REQUESTS = (2_285_714, 2_285_715, 4_000_000, 8_000_000, 10_000_000,
            10_666_667, 12_000_000, 12_800_000, 16_000_000)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def verify_manifest(root, manifest):
    rows = dict(line.split('  ', 1)[::-1] for line in manifest.read_text('utf-8').splitlines())
    assert rows
    for name, value in rows.items():
        assert digest(root / name) == value, name
    return len(rows)


def dividers(oscillator):
    divisors = (*map(Fraction, range(1, 15)), Fraction(3, 2), Fraction(5, 2))
    return {code: Fraction(oscillator) / divisor for code, divisor in enumerate(divisors)}


def select_rate(rates, limit):
    return max(((code, hz) for code, hz in rates.items() if hz <= limit),
               key=lambda row: row[1], default=(None, None))


def budget(review, rates):
    clock_bits = 12 * 512 * 8
    payload_bits = 4608 * 8
    target_us = payload_bits / 5
    groups = {'real': {}, 'synthetic': {}}
    for trial, projection in review['fixed_nonclock_projection_5mbps'].items():
        group = 'synthetic' if trial == 'L140' else 'real'
        source = review['l140_off'] if group == 'synthetic' else review['trials'][trial]
        period = source['scope']['timing_us']['period']['median']
        nonclock = period - clock_bits / 8
        assert abs(nonclock - projection['extra_us']) < 1e-6
        groups[group][trial] = {
            'cycles': source['scope']['cycles'], 'period_8mhz_us': period,
            'nonclock_us': nonclock,
            'projections': {str(hz): {
                'period_us': nonclock + clock_bits * 1e6 / hz,
                'payload_mbps': payload_bits / (nonclock + clock_bits * 1e6 / hz),
                'nonclock_to_recover_us': max(0, nonclock + clock_bits * 1e6 / hz - target_us),
            } for hz in rates},
        }
    assert len(groups['real']) == 6 and len(groups['synthetic']) == 1
    assert len(review['trials']) == 11
    return {'batch_budget_us': {mbps: payload_bits / mbps for mbps in (5, 6, 8)},
            'clock_us_8mhz': clock_bits / 8,
            'full_body_budget_s_5mbps': 3_393_986 * 8 / 5e6, **groups}


def audit(out):
    ats = out / 'ats-off/model'
    peer = out / 'uma-off'
    sources = {(ROOT, CLOCK): ('rate_hz * div2 >= 2u * SPI2_HOSC_HZ',
                              '(reg & ~fields) | best_code', '(readback & fields) != best_code'),
               (UMA, DMA): ('#define LD_TX_CH 29u', '#define LD_TX_CH 17u', '#define LD_RX_CH 30u',
                            '#define LD_RX_REQ 60u', '#define LD_TX_REQ 61u',
                            'req < 100u', '!= LD_STOP', 'ld_alias_conflict()')}
    source_hashes = {}
    for (root, relpath), markers in sources.items():
        source = root / relpath
        content = source.read_text('utf-8')
        assert all(marker in content for marker in markers), source
        source_hashes[str(source)] = digest(source)

    commands = json.loads((ats / 'compile_commands.json').read_text('utf-8'))
    paths = {Path(row['file']).resolve(): row['command'] for row in commands}
    assert (ROOT / CLOCK).resolve() in paths
    shell, = [path for path in paths if path.name == 'system_app_shell.c']
    assert shell.is_relative_to(ROOT)
    assert '-DP4_FILE10_DATA_HZ=8000000u' in paths[shell].split()
    cache = set((ats / 'CMakeCache.txt').read_text('utf-8').splitlines())
    assert {'P4_V219_RING_MODEL:BOOL=ON', 'P4_V219_RING_LIVE:BOOL=OFF',
            'P4_V227_CREDIT_POLL:BOOL=OFF', 'P4_V220_RECOVERY:BOOL=ON'} <= cache
    assert not list(ats.rglob('p4_local_key.h'))
    config = (ats / 'zephyr/.config').read_text('utf-8')
    hosc = int(re.search(r'^CONFIG_HOSC_CLK_MHZ=([0-9]+)$', config, re.M)[1]) * 1_000_000
    assert hosc == 32_000_000
    peer_command = (peer / 'command.txt').read_text('utf-8').replace(chr(92), '/')
    assert f'TOP_DIR={UMA.as_posix()}/startup/app_release' in peer_command
    assert 'P4_V219_RING_LIVE=1' in peer_command
    assert all(flag not in peer_command for flag in ('P4_V225_DATA_UNPACK=', 'SPI_LINK_TX_PRIORITY_PROBE='))
    symbols = (peer / 'nm.txt').read_text('utf-8')
    assert 'unpack_data225' not in symbols and 'p4_pack_guards' in symbols
    assert re.search(r'SPI_LINK_TX_PRIORITY_PROBE|P4_V225_DATA_UNPACK',
                     (peer / 'build.log').read_text('utf-8', errors='replace')) is None

    rates = dividers(hosc)
    selected = {request: select_rate(rates, request) for request in REQUESTS}
    expected = (None, 13, 7, 3, 3, 2, 2, 15, 1)
    assert tuple(code for code, _ in selected.values()) == expected
    l144 = out / 'l144-recomputed.json'
    return dict(heads={str(root): subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'],
                                                         text=True).strip() for root in (ROOT, UMA)},
                source_sha256=source_hashes,
                build_input_counts={'ats': verify_manifest(ROOT, ats.with_suffix('.sha256')),
                                    'uma': verify_manifest(UMA, peer / 'inputs.sha256')},
                build_sha256={str(path.relative_to(out)): digest(path) for path in (
                    ats / 'zephyr/zephyr.elf', ats / 'zephyr/zephyr.bin', ats / 'zephyr/.config',
                    peer / 'image/app.elf', peer / 'image/app.bin')},
                oscillator_hz=hosc,
                selected={request: {'divider_code': code, 'nominal_hz': float(hz) if hz else None,
                                    'readback_hz': int(hz) if hz else None}
                          for request, (code, hz) in selected.items()},
                l144_sha256=digest(l144),
                budget=budget(json.loads(l144.read_text('utf-8')), (8_000_000, 12_800_000, 16_000_000)))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('run_directory', type=Path)
    args = cli.parse_args()
    if not __debug__:
        cli.error('assertions required')
    result = audit(args.run_directory.resolve())
    json.dump(result, sys.stdout, indent=2)
    print()


if __name__ == '__main__':
    main()
