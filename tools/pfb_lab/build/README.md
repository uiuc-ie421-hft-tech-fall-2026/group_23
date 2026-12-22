# U55C channelizer • hft06

This is a standalone lab build. It includes the PFB with its ROM values embedded, the AXI stream wrapper, the HLS reader and writer, an XRT host test, and a deterministic reference produced by the fixed-point Python model. It needs no git checkout, Python packages or network downloads. Python 3 runs this ZIP directly.

## Start

Upload PFB_U55C.zip to your home directory on hft06. Run these separately from the hft06 shell.

    python3 ~/PFB_U55C.zip build
    python3 ~/PFB_U55C.zip status

The build uses the lab's Vivado and Vitis 2024.2 scripts in /tools/Xilinx and the xilinx_u55c_gen3x16_xdma_3_202210_1 development platform under /opt/xilinx/platforms. It requests a 125 MHz kernel clock. The build does not access any card. Use the installed shell on the card host.

The default working area is a new private directory in /var/tmp. This location is temporary. The launcher displays free space and the exact path it chose. If the lab designates another location, set PFB_SCRATCH to that existing writable directory before both commands. Large generated files and temporary files go under the working directory. Save the successful build before the host purges scratch storage.

## Retry just the link

If a previous run created all three .xo files and failed in step 4, upload the
updated ZIP and run the following in the same scratch environment.

    python3 ~/PFB_U55C.zip relink
    python3 ~/PFB_U55C.zip status

To select an older run, append its full directory path to the relink command.
The launcher checks the kernel sources against this archive and copies the three
objects into a new private directory. The previous log and files stay intact.
If the originals are missing or the sources have changed, use build instead.

Vitis 2024.2 accepted the standalone --freqhz=125000000 for HLS compilation
but rejected that form when linking on hft06. The link now requests 125 MHz
on Alveo clock 0 using --kernel_frequency 0:125. No card is required to link.

## Follow the build

The launcher starts a background process with nohup and saves its PID and log. The status command finds your latest run under the selected scratch directory and prints the last 20 log lines. The cluster can still end processes at logout, so leave the session open when possible. Check the status after reconnecting. A stopped process is never counted as a successful build. To diagnose an error, look for the first ERROR line in build.log and its surrounding messages.

The build creates pfb_stream.xo, pfb_read.xo and pfb_write.xo before the long Vitis link. Success means Vitis exited successfully, a hardware image was produced and the transfer archive passed a checksum test. Review the implementation timing reports before quoting performance. No hardware results are assumed.

## Transfer

On success, copy only PFB_Card.zip from the printed directory to a writable directory selected with PFB_WORK on hft02. Use the lab's approved transfer route. Guacamole's file browser can be used if enabled. The two hosts need not share filesystems. Keep the build log and timing report. See src/CARD.md for the host test. This launcher never changes drivers or the installed base shell.

## Optional local simulation

With Icarus Verilog installed, run python3 PFB_U55C.zip sim. The test applies backpressure to the RTL, compares all 128 outputs including tags and checks the final TLAST. This is separate from the Vitis build.

The 128-bin, 2x oversampled PFB uses 64 input samples per hop. This test uses 4,096 synthetic ci16 samples at 25.6 MS/s. The tones are at +1 and -1 MHz. The device selects bins 5 and 123. The input is a test-only mask and samples, independent of capture packet headers. The expected output includes FIR startup. No real capture data is needed.
