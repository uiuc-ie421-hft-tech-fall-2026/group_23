# Passive bistatic radar

Idea: FM broadcast transmitters on downtown Chicago towers (Willis/Sears,
John Hancock) are the illuminators. One RX channel records the direct
(reference) signal, the other records the surveillance signal containing
reflections off aircraft. Cross-correlating the two over range and Doppler
(the cross-ambiguity function) shows targets.

Why it fits the channelizer: each target FM station needs both its
reference and surveillance streams, about 2 × 200 kHz per station, which
is exactly the narrowband output the PFB produces.

## Plan

1. Work through the MATLAB Radar Toolbox bistatic example:
   <https://www.mathworks.com/help/radar/bistatic-radar.html>
2. Model the Chicago geometry: transmitter positions/power for chosen stations,
   receiver location, O'Hare/Midway approach paths.
3. Record real two-channel captures and run the cross-ambiguity function offline.
4. Validate detections against ADS-B (cheap RTL-SDR at 1090 MHz).

## Notes

- Direct-path interference cancellation is the main practical hurdle.
- Range resolution ≈ c / (2·B): about 750 m for a 200 kHz FM signal.
