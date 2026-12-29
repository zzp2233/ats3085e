"""Verify the two linked keyless DATA10 / compact-ACK firmware images."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'p4_v219'))
from memory_test import Host, Peer


if __name__ == '__main__':
    assert __debug__
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('ats', type=Path)
    parser.add_argument('uma', type=Path)
    args = parser.parse_args()
    peer = Peer(args.uma)
    peer.boundary()
    for size in (2, 3):
        Host(args.ats, Peer(args.uma)).test(size, compact=True)
    for fault in ('prepare', 'boundary', 'ready', 'guard', 'resume', 'corrupt', 'payload', 'token', 'scratch'):
        Host(args.ats, Peer(args.uma)).test(1, fault, compact=True)
