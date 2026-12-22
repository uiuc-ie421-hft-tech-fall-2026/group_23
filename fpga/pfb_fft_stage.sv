// One radix-2 DIF single-path delay-feedback stage. A slot can carry real
// data or a whole-frame bubble. Bubbles drain an isolated frame after input stops.
module pfb_fft_stage #(parameter integer SPAN = 128) (
    input wire clk, rst, ce,
    input wire in_tick, in_real,
    input wire signed [23:0] in_i, in_q,
    output wire out_tick, out_real,
    output wire signed [23:0] out_i, out_q
);
    localparam integer DELAY = SPAN / 2;
    localparam integer POS_BITS = $clog2(SPAN);
    localparam integer ADDR_BITS = DELAY == 1 ? 1 : $clog2(DELAY);
    reg [POS_BITS-1:0] position;
    wire second_half = position[POS_BITS-1];
    wire [ADDR_BITS-1:0] addr = position % DELAY;
    (* ram_style = "distributed" *) reg [47:0] delay_line [0:DELAY-1];
    wire signed [23:0] prev_i, prev_q;
    assign {prev_q, prev_i} = delay_line[addr];

    // Round each divided butterfly result to nearest, ties toward +infinity.
    function automatic signed [23:0] halve(input signed [25:0] value);
        halve = (value + 26'sd1) >>> 1;
    endfunction
    wire signed [23:0] sum_i = halve(prev_i + in_i);
    wire signed [23:0] sum_q = halve(prev_q + in_q);
    wire signed [23:0] diff_i = halve(prev_i - in_i);
    wire signed [23:0] diff_q = halve(prev_q - in_q);

    always @(posedge clk)
        if (!rst && ce && in_tick)
            delay_line[addr] <= second_half ? {diff_q, diff_i} : {in_q, in_i};

    reg primed, previous_group_real, tick1, real1;
    reg signed [23:0] path_i, path_q;
    always @(posedge clk) begin
        if (rst) begin
            position <= 0;
            primed <= 0;
            previous_group_real <= 0;
            tick1 <= 0;
            real1 <= 0;
        end else if (ce) begin
            tick1 <= in_tick && primed;
            real1 <= second_half ? in_real : previous_group_real;
            if (in_tick) begin
                position <= position + 1'b1;
                if (position == DELAY - 1) primed <= 1;
                if (second_half) previous_group_real <= in_real;
                path_i <= second_half ? sum_i : prev_i;
                path_q <= second_half ? sum_q : prev_q;
            end
        end
    end

    // Sums pass through with a unity twiddle. A delayed difference is
    // rotated as it leaves memory, keeping the multiplier out of the feedback path.
    generate if (SPAN <= 4) begin : trivial_rotation
        reg quarter_turn;
        always @(posedge clk)
            if (ce && in_tick) quarter_turn <= SPAN == 4 && !second_half && addr == 1;
        assign out_i = quarter_turn ? path_q : path_i;
        assign out_q = quarter_turn ? -path_i : path_q;
        assign out_tick = tick1;
        assign out_real = real1;
    end else begin : multiply_rotation
        reg [35:0] twiddles [0:63];
        initial $readmemh("pfb_twiddles.mem", twiddles);
        wire [5:0] index = second_half ? 0 : addr * (128 / SPAN);
        reg signed [17:0] cosine, sine;
        reg signed [41:0] ic, qs, isine, qc;
        reg signed [42:0] rotated_i, rotated_q;
        reg tick2, real2, tick3, real3;
        always @(posedge clk) begin
            if (ce) begin
                if (in_tick) {sine, cosine} <= twiddles[index];
                ic <= path_i * cosine;
                qs <= path_q * sine;
                isine <= path_i * sine;
                qc <= path_q * cosine;
                rotated_i <= ic - qs;
                rotated_q <= isine + qc;
            end
            if (rst) begin
                {tick2, tick3, real2, real3} <= 0;
            end else if (ce) begin
                {tick2, tick3} <= {tick1, tick2};
                {real2, real3} <= {real1, real2};
            end
        end
        assign out_i = (rotated_i + 43'sd32768) >>> 16;
        assign out_q = (rotated_q + 43'sd32768) >>> 16;
        assign out_tick = tick3;
        assign out_real = real3;
    end endgenerate
endmodule
