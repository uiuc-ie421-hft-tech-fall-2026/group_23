// Only these two kernels have XRT controls. The RTL between them is free-running.
#include <ap_axi_sdata.h>
#include <hls_stream.h>

using InputWord = ap_axiu<32, 0, 0, 0>;
using OutputWord = ap_axiu<128, 0, 0, 0>;

extern "C" void pfb_read(const ap_uint<32>* src, unsigned words, hls::stream<InputWord>& tx) {
#pragma HLS INTERFACE m_axi port=src offset=slave bundle=gmem
#pragma HLS INTERFACE s_axilite port=src bundle=control
#pragma HLS INTERFACE s_axilite port=words bundle=control
#pragma HLS INTERFACE s_axilite port=return bundle=control
#pragma HLS INTERFACE axis port=tx
    for (unsigned i = 0; i < words; ++i) {
#pragma HLS PIPELINE II=1
        InputWord beat;
        beat.data = src[i];
        beat.keep = -1;
        beat.strb = -1;
        beat.last = (i + 1 == words);
        tx.write(beat);
    }
}

extern "C" void pfb_write(ap_uint<128>* dst, unsigned records, hls::stream<OutputWord>& rx) {
#pragma HLS INTERFACE m_axi port=dst offset=slave bundle=gmem
#pragma HLS INTERFACE s_axilite port=dst bundle=control
#pragma HLS INTERFACE s_axilite port=records bundle=control
#pragma HLS INTERFACE s_axilite port=return bundle=control
#pragma HLS INTERFACE axis port=rx
    for (unsigned i = 0; i < records; ++i) {
#pragma HLS PIPELINE II=1
        OutputWord beat = rx.read();
        dst[i] = beat.data;
    }
}
