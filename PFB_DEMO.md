# 128-channel PFB · Jaymil Parikh · IE 421

Start with the [lab report and reproducible commands](docs/u55c-lab.md). The original team README describes the initial Pluto/Zynq plan. The accelerator demonstration targets the Alveo U55C and its stock XRT shell. The entire radio capture ran through the CPU reference. RTL simulation and a U55C hardware build passed. Physical card execution and throughput are pending because XRT reported zero devices.

- [Floating-point model](host/pluto_channelizer/pfb.py) and [integer reference](host/pluto_channelizer/pfb_fixed.py)
- [SystemVerilog core](fpga/pfb_channelizer.sv), [FFT](fpga/pfb_fft_stage.sv) and [U55C integration](fpga/u55c/README.md)
- [Measured spectrum](docs/pfb_results/spectrum.svg) and [power by channel](docs/pfb_results/power.csv)
- [Portable application builder](tools/pfb_lab/pack.py) for the FPGA build, real-data replay and offline signal checks

From this directory, run `uv run --frozen python tools/pfb_lab/demo.py` for the two-tone demonstration and the measured power comparison. The code needs NumPy and SciPy. The Python version is specified in pyproject.toml.
