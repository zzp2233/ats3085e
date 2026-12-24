"""Build V1.9.3 from this checkout with the Actions SDK. Never flash a board."""
import argparse
import os
from pathlib import Path
import runpy
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / "TAG_ZS3085E_241230"
APP = SDK / "application/bt_watch_no_psram"
BOARD = "ats3085e_dev_watch_ext_nor"


def build(profile, output, jobs):
    py = Path(sys.executable).parent
    gcc = Path(os.environ["GNUARMEMB_TOOLCHAIN_PATH"])
    key = Path(os.environ["P4_DEVICE_KEY_FILE"]).resolve(strict=True)
    os.environ.update(ZEPHYR_BASE=str(SDK / "zephyr"), ZEPHYR_TOOLCHAIN_VARIANT="gnuarmemb",
                      PYTHONUTF8="1", PATH=os.pathsep.join(map(str, [
                          py, py / "Scripts", gcc / "bin", os.environ["PATH"]])))
    cmake = str(py / "Scripts/cmake.exe")
    target = output / profile
    args = [cmake, "-G", "Ninja", "-B", str(target), "-S", str(APP), "-DBOARD=" + BOARD,
            "-DUSER_CACHE_DIR=" + str(output / "cache"), "-DP4_LOCAL_UPLOAD=ON",
            "-DP4_DEVICE_KEY_FILE=" + str(key)]
    if profile != "normal":
        overlays = ["epd_se0390nqz02.conf"]
        if profile == "w52":
            overlays.append("epd_se0368nqw52.conf")
        overlays.append(f"epd_v193_{profile}.conf")
        args.extend(["-DEPD_UTF8_TRIAL=OFF", "-DOVERLAY_CONFIG=" + ";".join(overlays)])
    subprocess.run(args, cwd=ROOT, check=True)
    subprocess.run([cmake, "--build", str(target), "-j", str(jobs)], cwd=ROOT, check=True)
    if profile != "normal":
        os.chdir(SDK / "zephyr")
        package = runpy.run_path("build.py")["build_firmware"]
        package(BOARD, str(target), str(SDK / "zephyr/boards/arm" / BOARD),
                str(APP), str(APP / "boards" / BOARD))
        if len(list((target / "_firmware").glob("*.fw"))) != 1:
            raise RuntimeError("Expected one packaged firmware in " + str(target))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=["w52", "legacy", "normal"])
    parser.add_argument("--output", type=Path, default=ROOT / ".local/epd193")
    parser.add_argument("-j", type=int, default=12)
    args = parser.parse_args()
    build(args.profile, args.output.resolve(), args.j)
