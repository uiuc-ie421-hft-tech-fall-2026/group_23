// One RX chain, 128 bins, 16 taps per branch, 64 input samples per hop.
// AXI stream words are {Q[15:0], I[15:0]}. Set channel_mask before the run.
module pfb_channelizer (
    input wire clk, rst,
    input wire [127:0] channel_mask,
    input wire [31:0] s_axis_tdata,
    input wire s_axis_tvalid,
    output wire s_axis_tready,
    output reg [31:0] m_axis_tdata,
    output reg [6:0] m_axis_tid,
    output reg [63:0] m_axis_tuser,
    output reg m_axis_tvalid,
    input wire m_axis_tready
);
    // Freeze the entire signal pipeline on a stalled selected output. The
    // input FIFO can still absorb ADC samples while the pipeline is stalled.
    wire ce = !m_axis_tvalid || m_axis_tready;
    reg [6:0] wr_ptr, rd_ptr;
    reg [7:0] fifo_count;
    (* ram_style = "distributed" *) reg [31:0] input_fifo [0:127];
    reg clearing, real_frame;
    reg [6:0] clear_addr, next_phase, captured, slot;
    assign s_axis_tready = !rst && fifo_count < 128;
    wire push = s_axis_tvalid && s_axis_tready;
    wire pop = !rst && ce && !clearing && !real_frame && captured < 64 && fifo_count != 0;
    wire start_frame = !clearing && (captured == 64 || (captured == 63 && pop));

    always @(posedge clk) begin
        if (push) input_fifo[wr_ptr] <= s_axis_tdata;
        if (rst) begin
            wr_ptr <= 0;
            rd_ptr <= 0;
            fifo_count <= 0;
        end else begin
            if (push) wr_ptr <= wr_ptr + 1'b1;
            if (pop) rd_ptr <= rd_ptr + 1'b1;
            case ({push, pop})
                2'b10: fifo_count <= fifo_count + 1'b1;
                2'b01: fifo_count <= fifo_count - 1'b1;
                default: ;
            endcase
        end
    end

    // history[r] packs x[n], x[n-128], ..., for the newest n with n mod 128 = r.
    // Collect a hop, then hold that snapshot while scanning the 128 FFT phases.
    (* ram_style = "distributed" *) reg [511:0] history [0:127];
    always @(posedge clk) begin
        if (!rst && clearing)
            history[clear_addr] <= 0;
        else if (pop)
            history[next_phase] <= {history[next_phase][479:0], input_fifo[rd_ptr]};
    end

    always @(posedge clk) begin
        if (rst) begin
            clearing <= 1;
            clear_addr <= 0;
            next_phase <= 0;
            captured <= 0;
            slot <= 0;
            real_frame <= 0;
        end else begin
            if (clearing) begin
                clear_addr <= clear_addr + 1'b1;
                if (clear_addr == 127) clearing <= 0;
            end
            if (pop) begin
                next_phase <= next_phase + 1'b1;
                captured <= captured + 1'b1;
            end
            if (ce) begin
                slot <= slot + 1'b1;
                if (slot == 127) begin
                    real_frame <= start_frame;
                    if (start_frame) captured <= 0;
                end
            end
        end
    end

    reg [287:0] coefficients [0:127];
    initial $readmemh("pfb_taps.mem", coefficients);
    wire [6:0] lag = next_phase - 7'd1 - slot;
    reg [511:0] samples;
    reg [287:0] weights;
    reg [5:0] fir_ticks, fir_real;
    always @(posedge clk) begin
        if (ce) begin
            samples <= history[slot];
            weights <= coefficients[lag];
        end
        if (rst) begin
            fir_ticks <= 0;
            fir_real <= 0;
        end else if (ce) begin
            fir_ticks <= {fir_ticks[4:0], 1'b1};
            fir_real <= {fir_real[4:0], real_frame};
        end
    end

    // Signed 16x18 products feed a four-level registered adder tree.
    wire signed [37:0] tree_i [0:30], tree_q [0:30];
    genvar tap, node, stage, b;
    generate for (tap = 0; tap < 16; tap = tap + 1) begin : fir_tap
        wire signed [15:0] xi = samples[32*tap +: 16];
        wire signed [15:0] xq = samples[32*tap+16 +: 16];
        wire signed [17:0] h = weights[18*tap +: 18];
        reg signed [33:0] product_i, product_q;
        always @(posedge clk) if (ce) begin
            product_i <= xi * h;
            product_q <= xq * h;
        end
        assign tree_i[15+tap] = product_i;
        assign tree_q[15+tap] = product_q;
    end
    for (node = 0; node < 15; node = node + 1) begin : fir_sum
        reg signed [37:0] sum_i, sum_q;
        always @(posedge clk) if (ce) begin
            sum_i <= tree_i[2*node+1] + tree_i[2*node+2];
            sum_q <= tree_q[2*node+1] + tree_q[2*node+2];
        end
        assign tree_i[node] = sum_i;
        assign tree_q[node] = sum_q;
    end endgenerate

    wire [7:0] tick, present;
    wire signed [23:0] fft_i [0:7], fft_q [0:7];
    assign tick[0] = fir_ticks[5];
    assign present[0] = fir_real[5];
    assign fft_i[0] = (tree_i[0] + 38'sd512) >>> 10;
    assign fft_q[0] = (tree_q[0] + 38'sd512) >>> 10;
    generate for (stage = 0; stage < 7; stage = stage + 1) begin : fft
        pfb_fft_stage #(.SPAN(128 >> stage)) butterfly (
            .clk(clk), .rst(rst), .ce(ce),
            .in_tick(tick[stage]), .in_real(present[stage]),
            .in_i(fft_i[stage]), .in_q(fft_q[stage]),
            .out_tick(tick[stage+1]), .out_real(present[stage+1]),
            .out_i(fft_i[stage+1]), .out_q(fft_q[stage+1])
        );
    end endgenerate

    function automatic [15:0] to_ci16(input signed [23:0] value);
        reg signed [24:0] rounded;
        begin
            rounded = (value + 25'sd32) >>> 6;
            if (rounded > 32767) to_ci16 = 16'h7fff;
            else if (rounded < -32768) to_ci16 = 16'h8000;
            else to_ci16 = rounded[15:0];
        end
    endfunction
    reg [6:0] order;
    reg [63:0] frame_index;
    wire [6:0] bin_id;
    generate for (b = 0; b < 7; b = b + 1)
        assign bin_id[b] = order[6-b];
    endgenerate
    always @(posedge clk) begin
        if (rst) begin
            order <= 0;
            frame_index <= 0;
            m_axis_tvalid <= 0;
        end else if (ce) begin
            m_axis_tvalid <= tick[7] && present[7] && channel_mask[bin_id];
            if (tick[7]) begin
                order <= order + 1'b1;
                if (present[7]) begin
                    m_axis_tdata <= {to_ci16(fft_q[7]), to_ci16(fft_i[7])};
                    m_axis_tid <= bin_id;
                    m_axis_tuser <= frame_index;
                    if (order == 127) frame_index <= frame_index + 1'b1;
                end
            end
        end
    end
endmodule
