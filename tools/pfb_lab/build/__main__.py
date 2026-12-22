"""Build or relink the U55C design, check status, or simulate the PFB."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

ARCHIVE = Path(sys.argv[0]).absolute()
ROOT = Path(os.environ.get("PFB_SCRATCH", "/var/tmp")).expanduser().resolve()
PREFIX = "u55c-pfb-{}-".format(os.getuid())
PLATFORM_ID = "xilinx_u55c_gen3x16_xdma_3_202210_1"
PLATFORM = Path("/opt/xilinx/platforms") / PLATFORM_ID / (PLATFORM_ID + ".xpfm")
VIVADO = Path("/tools/Xilinx/Vivado/2024.2/settings64.sh")
VITIS = Path("/tools/Xilinx/Vitis/2024.2/settings64.sh")
OBJECTS = ("pfb_stream.xo", "pfb_read.xo", "pfb_write.xo")
KERNEL_INPUTS = ("pfb_device.sv", "pfb_stream.v", "package.tcl", "movers.cpp")


def last_build():
    dirs = []
    for p in ROOT.glob(PREFIX + "*"):
        try:
            if (not p.is_symlink() and p.is_dir() and p.stat().st_uid == os.getuid()
                    and (p / "build.pid").is_file()):
                dirs.append(p)
        except OSError:
            continue
    return max(dirs, key=lambda d: (d / "build.pid").stat().st_mtime_ns, default=None)


def alive(work):
    try:
        pid = int((work / "build.pid").read_text().strip())
        os.kill(pid, 0)  # Check for the process without sending it a signal.
        return True
    except (OSError, ValueError):
        return False


def status():
    work = last_build()
    if work is None:
        sys.exit(f"No build for this user under {ROOT} on this machine.")
    print(f"Build directory  {work}")
    print(f"Log              {work}/build.log")
    result = work / "result"
    if result.is_file():
        print("Status           " + result.read_text().strip())
    elif alive(work):
        print("Status           RUNNING")
    else:
        print("Status           STOPPED without a completion record. Check the log.")
    with (work / "build.log").open("rb") as f:
        f.seek(max(0, os.fstat(f.fileno()).st_size - 24576))
        lines = f.read().decode(errors="replace").splitlines()
    print("\n".join(lines[-20:]))
    if result.is_file() and result.read_text().startswith("FAILED"):
        with (work / "build.log").open(errors="replace") as log:
            first = next((line.strip() for line in log if "ERROR:" in line), None)
        if first and first not in lines[-20:]:
            print("First error      " + first)
    if result.is_file() and result.read_text().strip() == "SUCCESS":
        print(f"Transfer to the card host when ready  {work}/PFB_Card.zip")


def unpack(directory):
    with zipfile.ZipFile(ARCHIVE) as bundle:
        for name in bundle.namelist():
            if name.startswith("src/") and len(Path(name).parts) == 2:
                (directory / Path(name).name).write_bytes(bundle.read(name))


def check_previous(previous):
    if previous is None:
        sys.exit("No previous build found. Use build to compile all three kernels.")
    if previous.is_symlink() or not previous.is_dir() or previous.stat().st_uid != os.getuid():
        sys.exit(f"Choose your own original build directory. Cannot reuse {previous}")
    if not (previous / "result").exists() and alive(previous):
        sys.exit(f"The original build is still active at {previous}.")
    with zipfile.ZipFile(ARCHIVE) as bundle:
        for name in KERNEL_INPUTS:
            path = previous / name
            if not path.is_file() or path.read_bytes() != bundle.read("src/" + name):
                sys.exit(f"Missing or changed {path}. Use build to regenerate the kernels.")
    for name in OBJECTS:
        path = previous / name
        if path.is_symlink() or not path.is_file() or not path.stat().st_size:
            sys.exit(f"Missing or empty {path}. Use build to regenerate the kernels.")


def build(action, previous):
    for path in (VIVADO, VITIS, PLATFORM):
        if not (path.is_file() and os.access(path, os.R_OK)):
            sys.exit(f"Missing or unreadable {path}. Run the build on hft06.")
    if not ROOT.is_dir() or not os.access(ROOT, os.W_OK | os.X_OK):
        sys.exit(f"Choose a writable directory with PFB_SCRATCH. Current value is {ROOT}")
    if any(ch.isspace() for ch in str(ROOT)):
        sys.exit("Use a scratch path without spaces for the FPGA tools.")
    last = last_build()
    if last and not (last / "result").exists() and alive(last):
        sys.exit(f"A build appears active at {last}. Check status first.")
    if action == "relink":
        previous = previous.expanduser().absolute() if previous else last
        check_previous(previous)
    print(f"Scratch  {ROOT}  ({shutil.disk_usage(ROOT).free / 2**30:.1f} GiB currently free)")
    work = Path(tempfile.mkdtemp(prefix=PREFIX, dir=ROOT))
    print(f"Build directory  {work}", flush=True)
    unpack(work)
    if action == "relink":
        for name in OBJECTS:
            shutil.copyfile(previous / name, work / name)
        (work / "reused-from.txt").write_text(str(previous) + "\n")
        print(f"Reusing three kernel objects from {previous}. Starting at step 4.")
    (work / "tmp").mkdir()
    env = os.environ.copy()
    env.update(TMPDIR=str(work / "tmp"), TEMP=str(work / "tmp"), TMP=str(work / "tmp"))
    with (work / "build.log").open("xb") as log:
        proc = subprocess.Popen(
            ["nohup", "bash", "build_hw.sh", str(VIVADO), str(VITIS), str(PLATFORM), action],
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            cwd=work, start_new_session=True, env=env,
        )
    (work / "build.pid").write_text(f"{proc.pid}\n")
    print(f"Started build process {proc.pid}. No card is accessed.")
    print(f"Live log  tail -f {work}/build.log")
    print(f"Status    python3 {ARCHIVE} status")


def simulate():
    for cmd in ("iverilog", "vvp"):
        if not shutil.which(cmd):
            sys.exit(f"Optional simulation needs {cmd}. The hardware build does not.")
    with tempfile.TemporaryDirectory(prefix="pfb-sim-") as d:
        work = Path(d)
        unpack(work)
        subprocess.run([sys.executable, "sim.py"], check=True, cwd=work)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["build", "relink", "status", "sim"])
    parser.add_argument("previous", nargs="?", type=Path,
                        help="original build directory for relink (default: most recent build)")
    args = parser.parse_args()
    if args.previous and args.command != "relink":
        parser.error("Only relink accepts a previous build directory")
    try:
        if args.command in ("build", "relink"):
            build(args.command, args.previous)
        else:
            {"status": status, "sim": simulate}[args.command]()
    except (OSError, subprocess.CalledProcessError, zipfile.BadZipFile) as e:
        sys.exit(str(e))
