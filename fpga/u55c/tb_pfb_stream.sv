// Exercise multiple independent captures without resetting the Vitis shell.
module tb_pfb_stream;
    reg ap_clk = 0, ap_rst_n = 0;
    always #4 ap_clk = ~ap_clk;

    reg [32:0] word;
    reg s_valid = 0, m_ready = 0;
    wire s_ready, m_valid, m_last;
    wire [127:0] data;
    wire [15:0] keep, strb;
    pfb_stream dut (
        .ap_clk(ap_clk), .ap_rst_n(ap_rst_n),
        .s_axis_tdata(word[31:0]), .s_axis_tkeep(4'hf), .s_axis_tstrb(4'hf),
        .s_axis_tlast(word[32]), .s_axis_tvalid(s_valid), .s_axis_tready(s_ready),
        .m_axis_tdata(data), .m_axis_tkeep(keep), .m_axis_tstrb(strb),
        .m_axis_tlast(m_last), .m_axis_tvalid(m_valid), .m_axis_tready(m_ready)
    );

    string src, dst;
    integer fi, fo, n, cycles = 0, sent = 0, drain = 0;
    reg [128:0] held;
    reg stalled = 0, stalled_last = 0, accepted = 0;
    initial begin
        if (!$value$plusargs("INPUT=%s", src) || !$value$plusargs("OUTPUT=%s", dst)
            || !$value$plusargs("N=%d", n)) $fatal(1, "Missing arguments");
        fi = $fopen(src, "r");
        fo = $fopen(dst, "w");
        if (!fi || !fo) $fatal(1, "Could not open test files");
        repeat (4) @(negedge ap_clk);
        ap_rst_n = 1;
        while (drain < 2048) begin
            if (!s_valid || accepted) begin
                s_valid = sent < n && ($urandom_range(3) != 0);
                if (s_valid && $fscanf(fi, "%h", word) != 1) $fatal(1, "Short stimulus");
            end
            m_ready = $urandom_range(3) != 0;
            // Force backpressure on the final record of every job.
            if (m_valid && m_last && !stalled_last) begin
                m_ready = 0;
                stalled_last = 1;
            end
            @(posedge ap_clk);
            accepted = s_valid && s_ready;
            if (accepted) sent = sent + 1;
            if (sent == n) drain = drain + 1;
            if (stalled && ({m_valid, m_last, data} !== {1'b1, held}))
                $fatal(1, "Output changed during a stall");
            if (m_valid && {keep, strb} !== 32'hffffffff)
                $fatal(1, "Partial output record");
            stalled = m_valid && !m_ready;
            held = {m_last, data};
            if (m_valid && m_ready) begin
                $fdisplay(fo, "%h", {m_last, data});
                if (m_last) stalled_last = 0;
            end
            cycles = cycles + 1;
            if (cycles > 16*n + 5000) $fatal(1, "No progress");
            @(negedge ap_clk);
        end
        $fclose(fi);
        $fclose(fo);
        $finish;
    end
endmodule
