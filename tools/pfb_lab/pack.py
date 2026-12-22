"""Build self-contained Python ZIP launchers from the checked-in U55C sources."""
from pathlib import Path
import runpy
import sys
from zipfile import ZipFile, ZIP_DEFLATED

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
FPGA = REPO / "fpga"
U55 = FPGA / "u55c"


def embedded(module, table, signal, width, count, indent):
    words = (FPGA / table).read_text().splitlines()
    if len(words) != count or any(4*len(word) != width or int(word,16)<0 for word in words):
        raise ValueError(f"Incorrect ROM shape in {table}")
    original = (FPGA / module).read_text()
    marker = f'initial $readmemh("{table}", {signal});'
    if original.count(marker) != 1:
        raise ValueError(f"Missing initialization in {module}")
    assignments = [f"    {signal}[{i}] = {width}'h{word};" for i,word in enumerate(words)]
    return original.replace(marker, ("\n"+" "*indent).join(["initial begin", *assignments, "end"]))


def write_app(name, entries):
    dest = HERE / 'dist' / name
    dest.parent.mkdir(exist_ok=True)
    with ZipFile(dest, 'w', ZIP_DEFLATED, compresslevel=9) as z:
        for key, data in sorted(entries.items()):
            if isinstance(data, Path):
                z.write(data, key)
            else:
                z.writestr(key, data)
    with ZipFile(dest) as z:
        if z.testzip() is not None:
            raise ValueError(f"CRC error in {name}")
    print("Created", dest)


def main():
    sys.path.insert(0, str(REPO / "host"))
    demo = runpy.run_path(str(U55 / "check.py"))
    job, expected = demo["make_job"](demo["tones"](), [5, 123])
    if len(expected) != 128:
        raise ValueError("Expected 128 reference records")
    common = {"tones.job": job, "golden.records": b"".join(expected), "host.cpp": U55/"host.cpp"}
    device = "// Generated U55C design with self-contained coefficient and twiddle ROMs.\n"
    device += embedded("pfb_fft_stage.sv","pfb_twiddles.mem","twiddles",36,64,8)
    device += "\n" + embedded("pfb_channelizer.sv","pfb_taps.mem","coefficients",288,128,4)
    tcl = (U55 / "package.tcl").read_text().replace("set fpga [file dirname $src]\n","")
    tcl = (tcl[:tcl.index("add_files")] +
           "add_files -norecurse [list [file join $src pfb_device.sv] [file join $src pfb_stream.v]]\n" +
           tcl[tcl.index("set_property top"):])
    build = HERE / "build"
    kernels = {f: U55/f for f in ("link.cfg", "movers.cpp", "pfb_stream.v", "tb_pfb_stream.sv")}
    kernels.update({"package.tcl": tcl, "pfb_device.sv": device, **common})
    for name in ["card.py","make_card.py","sim.py","build_hw.sh","CARD.md"]:
        kernels[name] = build/name
    write_app("PFB_U55C.zip", {"__main__.py":build/"__main__.py", "README.md":build/"README.md",
                                **{"src/"+name: data for name,data in kernels.items()}})
    write_app("PFB_Replay.zip", {**common, **{n:FPGA/n for n in ("pfb_taps.mem","pfb_twiddles.mem")},
                                 **{p.name:p for p in (HERE/"replay").glob("*.py")}})
    write_app("Pluto_Probe.zip", {n:HERE/"probe"/n for n in ("__main__.py","probe.cpp","README.md")})


if __name__ == "__main__":
    main()
