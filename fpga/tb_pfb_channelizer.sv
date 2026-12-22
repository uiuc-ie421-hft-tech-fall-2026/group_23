`timescale 1ns/1ps
module tb_pfb_channelizer;
    reg clk = 0;
    always #4 clk = !clk;  // 125 MHz
    reg rst = 1, s_axis_tvalid = 0, m_axis_tready = 0;
    reg [127:0] channel_mask;
    reg [31:0] s_axis_tdata = 0;
    wire s_axis_tready, m_axis_tvalid;
    wire [31:0] m_axis_tdata;
    wire [6:0] m_axis_tid;
    wire [63:0] m_axis_tuser;
    pfb_channelizer dut (.*);

    string input_path, output_path;
    integer source, sink, total, paced, stalls, restart;
    integer cycle, sent = 0, drain = 0, phase = 0;
    reg [31:0] random_state = 32'h8e16a4c5;
    reg [102:0] held;
    reg blocked = 0, accepted = 0, saw_backpressure = 0;
    initial begin
        if (!$value$plusargs("INPUT=%s", input_path) ||
            !$value$plusargs("OUTPUT=%s", output_path) ||
            !$value$plusargs("N=%d", total) || !$value$plusargs("MASK=%h", channel_mask) ||
            !$value$plusargs("PACED=%d", paced) || !$value$plusargs("STALLS=%d", stalls) ||
            !$value$plusargs("RESTART=%d", restart)) $fatal(1, "missing test parameters");
        source = $fopen(input_path, "r");
        sink = $fopen(output_path, "w");
        if (!source || !sink) $fatal(1, "could not open vector files");
        repeat (4) @(negedge clk);
        if (restart) begin
            rst = 0;
            s_axis_tvalid = 1;
            s_axis_tdata = 32'hfaceb00c;
            repeat (1200) @(negedge clk);
            if (!m_axis_tvalid) $fatal(1, "pre-reset stream failed to reach the stalled output");
            rst = 1;
            s_axis_tvalid = 0;
            repeat (3) @(negedge clk);
        end
        rst = 0;
        for (cycle = 0; cycle < 14*total+5000 && drain < 2100; cycle = cycle+1) begin
            random_state = {random_state[30:0],
                random_state[31] ^ random_state[21] ^ random_state[1] ^ random_state[0]};
            m_axis_tready = !stalls ||
                ((cycle < 600 || cycle >= 1450) && random_state[2:0] != 0);
            if (accepted) s_axis_tvalid = 0;
            // 25.6 MSPS / 125 MHz = 128 / 625. The other source sends bursts.
            phase = phase + 128;
            if (sent < total && !s_axis_tvalid && (paced ? phase >= 625 : random_state[5:3] != 0)) begin
                if ($fscanf(source, "%h", s_axis_tdata) != 1) $fatal(1, "short input file");
                s_axis_tvalid = 1;
            end
            if (phase >= 625) phase = phase - 625;
            @(posedge clk);
            accepted = s_axis_tvalid && s_axis_tready;
            if (accepted) sent = sent + 1;
            if (s_axis_tvalid && !s_axis_tready) begin
                saw_backpressure = 1;
                if (paced) $fatal(1, "backpressure at nominal ADC rate");
            end
            if (blocked && (m_axis_tvalid !== 1'b1 ||
                {m_axis_tuser, m_axis_tid, m_axis_tdata} !== held))
                $fatal(1, "output changed while stalled");
            blocked = m_axis_tvalid && !m_axis_tready;
            held = {m_axis_tuser, m_axis_tid, m_axis_tdata};
            if (m_axis_tvalid && m_axis_tready) begin
                if ((^held) === 1'bx) $fatal(1, "unknown output");
                $fdisplay(sink, "%0d %0d %0d %0d", m_axis_tuser, m_axis_tid,
                    $signed(m_axis_tdata[15:0]), $signed(m_axis_tdata[31:16]));
            end
            if (sent == total) drain = drain + 1;
            @(negedge clk);
        end
        if (sent != total || drain < 2100) $fatal(1, "stream timed out");
        if (stalls && total > 2048 && !saw_backpressure) $fatal(1, "expected FIFO backpressure");
        $fclose(source);
        $fclose(sink);
        $finish;
    end
endmodule
