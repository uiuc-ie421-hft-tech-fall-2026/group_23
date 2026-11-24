# PFB channelizer

## Goal

Take the AD9361's wideband capture of the FM broadcast band (88–108 MHz,
200 kHz channel spacing in the US) and send only the N channels we were asked
for to the host, so 1 GbE stays well under capacity even with both RX chains.

## Approach

1. **Polyphase filter bank (PFB):** one prototype low-pass FIR, split into M
   branches, followed by an M-point FFT. It costs about as much as one FIR plus one
   FFT and gives you *all* M channels at once. With fs = 20 MSPS and M = 100
   the bins land exactly on the 200 kHz FM grid (if the LO is set on a channel).
2. **Channel select:** keep only the N requested bins and drop the rest before DMA.
3. **Per-channel cleanup (optional):** a small resampler/FIR per kept channel.

## Open questions

- **Critically sampled vs oversampled.** The reference (`pfb.py`) is critically
  sampled (decimate by M), so FM signals (±100 kHz deviation + guard) alias at
  bin edges. A 2× oversampled PFB (decimate by M/2) is probably needed.
- **M must be a power of 2 for the Xilinx FFT IP.** If so, 20 MSPS / 128 gives
  156.25 kHz bins, which don't line up with FM channels. Options: set fs so that fs/M = 200 kHz
  (25.6 MSPS, M=128), or use a fine-tune NCO per channel.
- **Fixed-point widths** for 12-bit ADC input through FIR and FFT; check
  them against the Python model.
- **Resources:** count DSP48 and BRAM against the Zynq-7020 (220 DSP, 140 BRAM36).

## Reading

- harris, *Multirate Signal Processing for Communication Systems*: the standard PFB text.
- "Digital receivers and transmitters using polyphase filter banks for wireless
  communications" (harris, Dick, Rice, IEEE TMTT 2003).
- CASPER PFB/FFT blocks (radio astronomy, open source FPGA designs).
- Analog Devices HDL repo (`adi/hdl`), `projects/pluto` for the reference design.
