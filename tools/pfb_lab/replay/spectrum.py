"""Build a standalone plot of the quantized, steady-state CPU outputs."""
import math


def plot(path, power, rate, lo, settled):
    offsets = list(range(-64,64))
    values = [power[b % 128] for b in offsets]
    positive = [10*math.log10(v) for v in values if v > 0]
    top = math.ceil(max(positive, default=0)) + 1
    bottom = math.floor(min(positive, default=-4)) - 1
    step = max(1, math.ceil((top-bottom)/5))
    bottom = top - 5*step
    y = lambda v: 158 + 310*(top-v)/(top-bottom)
    x = lambda b: 94 + (b+64)*8
    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="624" viewBox="0 0 1200 624">',
           '<title>CPU channelizer output power by frequency offset</title>',
           '<rect width="1200" height="624" fill="#f8fbfc"/>',
           '<g font-family="DejaVu Sans, sans-serif" fill="#102e47">',
           '<text x="58" y="47" font-size="15" fill="#08776f" font-weight="bold" letter-spacing="2">PLUTO   /   128-CHANNEL PFB   /   CPU REFERENCE</text>',
           '<text x="56" y="92" font-size="33" font-weight="bold">Mean channel power</text>',
           f'<text x="58" y="125" font-size="17">LO {lo/1e6:.6f} MHz    •    Input {rate/1e6:g} MS/s    •    {rate/128:,.3f} Hz spacing    •    {settled:,} settled frames</text>',
           '<rect x="90" y="158" width="1024" height="310" fill="#ffffff"/>']
    for v in range(bottom,top+1,step):
        out.append(f'<path d="M90 {y(v)}h1024" fill="none" stroke="#d6e1e7"/>')
        out.append(f'<text x="76" y="{y(v)+5}" font-size="15" text-anchor="end">{v}</text>')
    for b in range(-64,64,16):
        out.append(f'<text x="{x(b)}" y="496" text-anchor="middle" font-size="14">{b*rate/128000:g}</text>')
    for b, v in zip(offsets,values):
        if v <= 0:
            continue
        height = y(10*math.log10(v))
        color = "#e57c2f" if b == 0 else "#08776f"
        out.append(f'<rect x="{x(b)-3}" y="{height}" width="6" height="{468-height}" fill="{color}">'
                   f'<title>Bin {b%128}, {b*rate/128000:+g} kHz, {v:.6g} counts squared</title></rect>')
    out.extend(['<text x="602" y="533" font-size="17" text-anchor="middle">Frequency offset from LO (kHz)</text>',
                '<text x="58" y="577" font-size="16">Power in dB relative to 1 squared ADC count. Orange marks the LO bin. Empty bins rounded to zero.</text>',
                '<text x="58" y="601" font-size="14" fill="#506978">The first 31 frames are excluded. Values are uncalibrated and include the effect of integer rounding.</text>',
                '</g></svg>'])
    path.write_text("\n".join(out), encoding="utf-8")
