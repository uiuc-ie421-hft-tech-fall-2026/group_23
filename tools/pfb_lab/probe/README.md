# Pluto offline spectrum and GPS L1 C/A checks

Run on hft02 with Python 3 and g++ (C++17). Pass the directory that contains the original rx.ci16 and rx.json from pluto_rx.py. Set CAPTURE to that directory. If the ZIP is in your home directory, use

    python3 ~/Pluto_Probe.zip "$CAPTURE" --gps

Omit --gps to run just the spectrum test. This ZIP contains source code. It compiles the helper in a private temporary directory under the capture folder, removes the temporary files on exit, and prints results. It opens no network connections, changes no radio settings and uses no accelerator. It requires the original sign-extended, little-endian, interleaved I/Q capture at 2 MS/s. The PFB power CSV and individual subbands do not contain the same information.

## Line stability

The program uses a 65,536-point Hann FFT of each 32.768 ms slice. The grid spacing is 30.5176 Hz, eight times finer than the 8,192-point diagnostic. The grid describes the FFT, not the accuracy of the radio clock. The summary reports the strongest line and the share of center-band power within 500 Hz of baseband zero. It looks separately at the band from +54.6875 to +70.3125 kHz, the nominal interval for PFB bin 4. The band boundaries use lower-inclusive, upper-exclusive FFT bins.

The first count gives the number of slices whose maximum is within two FFT bins of the maximum in the averaged spectrum. The second counts slices where a line in that neighborhood reaches at least 10 times the median power across the band. Those two tests distinguish a recurring line from a persistent imbalance across an entire band. They are descriptive and do not identify the source or establish phase coherence. A receiver artifact, a nearby emitter or another cause could produce a line.

## Optional GPS screen

For the recorded LO of 1,574,919,998 Hz, the nominal GPS L1 carrier is at +500,002 Hz in baseband. This is a separate test from the feature around +64 kHz. The upper side of the GPS signal is partially outside this capture. The search assumes the standard positive-frequency convention for I + jQ.

The helper checks public GPS L1 C/A codes 1 through 32 against their published ten-chip prefixes. It mixes the input to baseband using the nominal offset plus trial residuals from -12 to +12 kHz in 500 Hz steps. For each millisecond it removes the complex mean and computes a circular correlation over all 2,000 sample delays. It sums correlation power over 20 such periods and repeats with the next 20 ms. It uses only the first 40 ms for this optional screen. The frequency residual includes radio oscillator error as well as Doppler.

For each PRN, the strongest delay relative to the mean at each trial frequency competes across the frequency grid, independently in each block. Candidates require both peak-to-mean ratios to reach 2.5 and both peak-to-next ratios to reach 1.3. The next peak is measured outside a circular guard of three samples at the same frequency. Both winners must agree within two delay samples modulo 2,000 and one frequency step. These are engineering heuristics, without a calibrated false-alarm probability. Interference and other signals can produce spurious peaks. Tracking, longer observations, and repeated tests are needed to confirm reception. An empty result can occur with weak signals, limited bandwidth, antenna issues, discontinuities or frequency error.

## Checks and references

The local tests compared the spectral calculations with NumPy, recovered synthetic PRNs 1 and 32 with independently generated G2 delays and opposite frequency shifts, and found no candidates in a noise-plus-tones control. The lab recording remains on hft02.

- GPS interface specification IS-GPS-200N, sections 3.3.1.1 and 3.3.2.3 and table 3-Ia
  https://www.gps.gov/sites/default/files/2025-07/IS-GPS-200N.pdf
- GNSS-SDR, acquisition and parallel code phase search
  https://gnss-sdr.org/docs/sp-blocks/acquisition/
