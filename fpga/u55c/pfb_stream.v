// Free-running Vitis kernel. The first four 32-bit words of each transfer
// are the channel mask, low word first. Then come complete 64-sample hops.
module pfb_stream (
    (* X_INTERFACE_PARAMETER = "XIL_INTERFACENAME ap_clk, ASSOCIATED_RESET ap_rst_n" *)
    (* X_INTERFACE_INFO = "xilinx.com:signal:clock:1.0 ap_clk CLK" *)
    input  wire         ap_clk,
    (* X_INTERFACE_PARAMETER = "XIL_INTERFACENAME ap_rst_n, POLARITY ACTIVE_LOW" *)
    (* X_INTERFACE_INFO = "xilinx.com:signal:reset:1.0 ap_rst_n RST" *)
    input  wire         ap_rst_n,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 s_axis TDATA" *)
    input  wire [31:0]  s_axis_tdata,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 s_axis TKEEP" *)
    input  wire [3:0]   s_axis_tkeep,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 s_axis TSTRB" *)
    input  wire [3:0]   s_axis_tstrb,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 s_axis TLAST" *)
    input  wire         s_axis_tlast,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 s_axis TVALID" *)
    input  wire         s_axis_tvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 s_axis TREADY" *)
    output wire         s_axis_tready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 m_axis TDATA" *)
    output wire [127:0] m_axis_tdata,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 m_axis TKEEP" *)
    output wire [15:0]  m_axis_tkeep,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 m_axis TSTRB" *)
    output wire [15:0]  m_axis_tstrb,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 m_axis TLAST" *)
    output wire         m_axis_tlast,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 m_axis TVALID" *)
    output wire         m_axis_tvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 m_axis TREADY" *)
    input  wire         m_axis_tready
);
    localparam HEADER = 2'd0, SCAN = 2'd1, FEED = 2'd2, DRAIN = 2'd3;
    reg [1:0] state;
    reg [1:0] mask_word;
    reg [127:0] mask;
    reg [6:0] scan_pos, last_bin;
    reg [31:0] sample_index;

    // The DIF FFT visits bins in bit-reversed order. Identify the final
    // selected bin once per transfer, while the core is held in reset.
    wire [6:0] scan_bin = {scan_pos[0], scan_pos[1], scan_pos[2], scan_pos[3],
                           scan_pos[4], scan_pos[5], scan_pos[6]};
    wire active = state == FEED || state == DRAIN;
    wire core_ready, core_valid;
    wire [31:0] iq;
    wire [6:0] bin_id;
    wire [63:0] frame;
    assign s_axis_tready = ap_rst_n && (state == HEADER || (state == FEED && core_ready));
    wire accepted = s_axis_tvalid && s_axis_tready;

    pfb_channelizer core (
        .clk(ap_clk), .rst(!ap_rst_n || !active), .channel_mask(mask),
        .s_axis_tdata(s_axis_tdata), .s_axis_tvalid(state == FEED && s_axis_tvalid),
        .s_axis_tready(core_ready), .m_axis_tdata(iq), .m_axis_tid(bin_id),
        .m_axis_tuser(frame), .m_axis_tvalid(core_valid), .m_axis_tready(m_axis_tready)
    );

    // Store all tags in memory with the sample, including the 64-bit index.
    assign m_axis_tdata = {frame, 25'b0, bin_id, iq};
    assign m_axis_tkeep = 16'hffff;
    assign m_axis_tstrb = 16'hffff;
    assign m_axis_tvalid = ap_rst_n && active && core_valid;
    assign m_axis_tlast = m_axis_tvalid && state == DRAIN &&
                          frame == {38'b0, sample_index[31:6]} && bin_id == last_bin;

    always @(posedge ap_clk) begin
        if (!ap_rst_n) begin
            state <= HEADER;
            mask_word <= 0;
        end else begin
            case (state)
                HEADER: if (accepted) begin
                    mask <= {s_axis_tdata, mask[127:32]};
                    mask_word <= mask_word + 1'b1;
                    if (mask_word == 3) begin
                        state <= SCAN;
                        scan_pos <= 0;
                    end
                end
                SCAN: begin
                    if (mask[scan_bin]) last_bin <= scan_bin;
                    scan_pos <= scan_pos + 1'b1;
                    if (scan_pos == 127) begin
                        state <= FEED;
                        sample_index <= 0;
                    end
                end
                FEED: if (accepted) begin
                    if (s_axis_tlast) state <= DRAIN;
                    else sample_index <= sample_index + 1'b1;
                end
                DRAIN: if (m_axis_tlast && m_axis_tready) state <= HEADER;
            endcase
        end
    end
endmodule
