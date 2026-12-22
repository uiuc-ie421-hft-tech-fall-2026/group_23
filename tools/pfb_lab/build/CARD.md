# hft02 • XRT two-tone test

Set PFB_WORK to a writable team data directory and store this ZIP there. From that folder, run the following in an hft02 terminal.

    source /opt/xilinx/xrt/setup.sh
    xrt-smi examine
    python3 PFB_Card.zip host

The host command compiles the C++17 test with XRT headers and libxrt_coreutil. It does not access the card. It works independently of driver readiness if the development files are installed.

If XRT lists zero devices, stop here. Have the lab check the drivers and device permissions. When the U55C is accessible, check the assigned device and shell compatibility with the build platform. The archive includes platform.txt and, when available, xclbin-info.txt. The expected development platform is xilinx_u55c_gen3x16_xdma_3_202210_1.

Run the next command only when the team has the card available, the shell is compatible, and the assigned XRT device index is 0. Substitute the actual index if it differs. This command loads a user design on the selected card.

    python3 PFB_Card.zip run --device 0

The run compiles a fresh host, checks the image checksum, loads the xclbin, transfers the two-tone capture and compares every record with the fixed-point reference. All output goes into a new private directory under the team directory. Expected success is 4,096 complex samples and 128 exact records. A mismatch reports the record number plus the actual and expected (I, Q, bin, frame). No driver changes, reset, firmware updates or privileged commands are performed.
