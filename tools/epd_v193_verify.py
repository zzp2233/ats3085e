"""Offline checks for the two V1.9.3 packages and the normal P4 build."""
import argparse
import hashlib
from pathlib import Path
import re
import struct
import xml.etree.ElementTree as ET
import zlib

from elftools.elf.elffile import ELFFile


def check_package(target, marker):
    stage = target / "_firmware"
    source = stage / "bin_orig"
    firmware, = stage.glob("*.fw")
    data = firmware.read_bytes()
    assert data[:8] == b"ACTTEST0" and struct.unpack_from("<I", data, 20)[0] == len(data)
    expected = {"upgrade.fw", "acttest.ap", "atttest.bin", "att_adfu.bin", "config.txt",
                "config.xml", "resource.zip", "SutPatch.bin", "fonts.bin"}
    for i in range(data[12]):
        name, start, size, crc = struct.unpack_from("<12s4xII4xI", data, 32 + 32 * i)
        name = name.rstrip(b"\0").decode()
        expected.remove(name)
        payload = data[start:start + size]
        assert len(payload) == size and zlib.crc32(payload) == crc, name
        folder = source if name == "fonts.bin" else source / "ATT"
        assert payload == (folder / name).read_bytes(), name
    assert not expected, expected

    parts = ET.parse(stage / "firmware.xml").findall("./partitions/partition")
    disk, = (p for p in parts if p.findtext("name") == "udisk")
    limit = int(disk.findtext("address"), 16)
    assert limit == 0xbe0000
    assert all(disk.findtext(f"enable_{k}") == "false" for k in ("dfu", "raw", "ota"))
    maker = (source / "fw_maker.cfg").read_text()
    product = (source / "product.ini").read_text()
    writes = [(n, int(a, 16)) for n, a in re.findall(r'^WFILE="([^"]+)",(0x[\da-f]+);', maker, re.M)]
    direct = [(n, int(a, 16)) for a, n in re.findall(r"^swrite (0x[\da-f]+) 0 (\S+)$", product, re.M)]
    assert len(writes) == maker.count("WFILE=") and len(direct) == product.count("swrite ")
    assert set(direct) == set(writes) | {("fonts.bin", 0x400000)}
    assert re.findall(r"^serase .+$", product, re.M) == ["serase 0x0 16384 0"]
    assert "udisk.bin" not in maker + product and ("app.bin", 0x24000) in writes
    for name, addr in direct:
        part, = (p for p in parts if p.findtext("file_name") == name
                 and int(p.findtext("file_address"), 16) == addr)
        end = int(part.findtext("address"), 16) + int(part.findtext("size"), 16)
        assert addr + (source / name).stat().st_size <= min(limit, end), name

    packed = (source / "app.bin").read_bytes()
    linked = (target / "zephyr/zephyr.bin").read_bytes()
    assert b"EPD15_V1_9_R3_V1.9.3 " + marker in packed
    assert linked[64:] == packed[64:len(linked)] and len(linked) <= len(packed) <= len(linked) + 512
    raw, = stage.glob("*_raw.bin")
    with raw.open("rb") as f:
        f.seek(0x24000)
        assert f.read(len(packed)) == packed
    print("PASS", target.name, "ATF, app, raw, UDISK; sha256", hashlib.sha256(data).hexdigest())


def check_commands(elf, symbols):
    # Zephyr on this board uses 32-bit pointers and a 20-byte shell command entry.
    def read(address, size):
        elf.stream.seek(next(elf.address_offsets(address, size)))
        return elf.stream.read(size)

    def table(address, count):
        tag, ptr = struct.unpack("<2I", read(address, 8))
        assert tag == 0
        commands = {}
        for i in range(count):
            name, _, sub, handler, argc, opt = struct.unpack("<4I2B2x", read(ptr + 20 * i, 20))
            if not name:
                break
            commands[read(name, 32).split(b"\0")[0].decode()] = (sub, handler, argc, opt)
        return commands

    def address(name):
        symbol, = symbols.get_symbol_by_name(name)
        return symbol["st_value"]

    root = table(address("shell_cmd_epd"), 1)
    epd = table(root["epd"][0], 16)
    for name, argc in {"pages": 4, "pdf": 8}.items():
        assert epd[name][1:] == (address("cmd_pdf"), argc, 0)
    for name in ("probe", "wireframe", "failnext"):
        assert epd[name][1:] == (address("cmd_wire"), 1, 0)
    ui = table(epd["ui"][0], 6)
    assert set(ui) == {"shelf", "move", "select", "redraw", "standby"}
    assert all(item[1:] == (address("cmd_ui"), 1, 0) for item in ui.values())
    flow = table(epd["flow"][0], 19)
    expected = {"open": 2, "next": 1, "prev": 1, "chapter": 2, "size": 2, "back": 1,
                "resume": 2, "toc": 1, "mark": 1, "find": 1, "hit": 2, "stats": 1,
                "fault": 2, "links": 1, "link": 2, "return": 1, "cover": 1}
    assert flow.keys() == expected.keys()
    for name, argc in expected.items():
        assert flow[name][1:] == (address("cmd_flow"), argc, int(name == "find")), name
    reader = table(epd["reader"][0], 11)
    assert set(reader) == {"txt", "list", "resume", "open", "next", "prev", "close",
                           "mode", "frames", "status"}
    for name, item in reader.items():
        fn = name if name in ("open", "mode", "frames", "status") else "step"
        argc = 2 if name in ("open", "mode", "frames") else 1
        assert item[1:] == (address("cmd_reader_" + fn), argc, 0), name


def verify(target):
    normal = target.name == "normal"
    w52 = target.name == "w52"
    config = set((target / "zephyr/.config").read_text(encoding="utf-8").splitlines())
    with (target / "zephyr/zephyr.elf").open("rb") as f:
        elf = ELFFile(f)
        symbols = elf.get_section_by_name(".symtab")
        lookup = symbols.get_symbol_by_name
        assert lookup("shell_p4uploadfile")
        for name in ("reader_utf8_next", "epd_native_pdf", "shell_cmd_epd"):
            assert bool(lookup(name)) == (not normal), name
        if normal:
            assert "CONFIG_EPD_SE0390NQZ02=y" not in config
            print("PASS normal P4 without EPD")
            return
        for name in ("spi_acts_config_3", "spi_acts_epd_tx", "spi_acts_epd_prepare",
                     "spi_acts_epd_report", "__device_i2cmt1_acts", "epub_prepare",
                     "shell_spi2ram", "shell_spi2rampair", "epd_reader_shutdown"):
            assert lookup(name), name
        assert not lookup("__device_i2cmt0_acts")
        assert lookup("epd_txt_frame")[0]["st_size"] == (52272 if w52 else 54000)
        assert lookup("image_block")[0]["st_size"] == (396 if w52 else 60000)
        if w52:
            assert lookup("pdf_work")[0]["st_size"] == 60000
            assert lookup("gc_lut")[0]["st_size"] == 245
            assert not lookup("du_lut") and not lookup("epd_moon")
        else:
            assert lookup("epd_tx_complete")
        check_commands(elf, symbols)
    for option, enabled in {"EPD_SPI3": True, "EPD_SE0368NQW52": w52, "EPD_W52_READER": w52,
                            "EPD_SPI3_DMA": not w52, "EPD_PDF_SHELF_BOOT": not w52,
                            "EPD_SE0368NQW52_PREVIEW": False, "SENSOR_HR_HX3605": False,
                            "SENSOR_ALGO_HR_HX3605": False}.items():
        assert (f"CONFIG_{option}=y" in config) == enabled, option
    assert f"CONFIG_EPD_SPI3_HZ={4000000 if w52 else 8000000}" in config
    assert f"CONFIG_EPD_SPI3_COLUMNS={4 if w52 else 600}" in config
    check_package(target, b"SE0368NQW52 UC8279 GC scan=2" if w52 else b"SE0390NQZ02 legacy")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O to enable verification")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / ".local/epd193")
    output = parser.parse_args().output
    for profile in ("normal", "w52", "legacy"):
        verify(output / profile)
