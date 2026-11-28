// The chip top level, driven only through its pins, with a model of a serial flash chip
// holding the image. Results must equal the reference machine's, and every activation write
// inside the chip must match its trace in order.
`include "tb_params.vh"
module top_tb;
    reg clk = 0, rst_n = 0, ena = 1;
    reg host_cs_n = 1, host_sck = 0, host_mosi = 0;
    wire [7:0] uo_out, uio_out, uio_oe;
    reg flash_miso = 0;
    wire [7:0] ui_in = {5'b00000, host_mosi, host_sck, host_cs_n};
    wire [7:0] uio_in = {5'b00000, flash_miso, 2'b00};
    tt_um_heddle2 dut (.ui_in(ui_in), .uo_out(uo_out), .uio_in(uio_in), .uio_out(uio_out), .uio_oe(uio_oe),
                       .ena(ena), .clk(clk), .rst_n(rst_n));
    always #5 clk = !clk;
    wire host_miso = uo_out[0];
    wire flash_cs_n = uio_out[0], flash_mosi = uio_out[1], flash_sck = uio_out[3];

    // ---- serial flash model: read command 03h with a 24-bit address, data until deselected
    reg [7:0] flash [0:`TB_IMAGE_BYTES-1];
    reg [31:0] command;
    integer clocks_in = 0, reads = 0;
    always @(posedge flash_cs_n) clocks_in = 0;
    always @(posedge flash_sck) if (!flash_cs_n) begin
        if (clocks_in < 32) command = {command[30:0], flash_mosi};
        clocks_in = clocks_in + 1;
        if (clocks_in == 32) begin
            reads = reads + 1;
            if (command[31:24] !== 8'h03) begin $display("FAIL: flash command %h", command[31:24]); $fatal; end
        end
    end
    always @(negedge flash_sck) if (!flash_cs_n && clocks_in >= 32)
        flash_miso = flash[command[23:0] + (clocks_in - 32) / 8][7 - (clocks_in - 32) % 8];

    // ---- activation writes inside the chip
    reg [11:0] requests [0:`TB_REQUESTS-1];
    reg [83:0] trace [0:`TB_TRACE-1];
    integer at = 0, writes = 0, tokens = 0, request, index, busy_clocks = 0;
    always @(posedge clk) begin
        if (uo_out[6]) busy_clocks = busy_clocks + 1;
        if (dut.top.a_we && dut.top.enable) begin
            if (trace[at][83:80] !== 4'd0 || trace[at][79:64] !== dut.top.a_addr[15:0] || trace[at][63:0] !== dut.top.a_wdata) begin
                $display("FAIL write %0d (trace line %0d): address %h data %h, expected %h %h",
                         writes, at, dut.top.a_addr, dut.top.a_wdata, trace[at][79:64], trace[at][63:0]);
                $fatal;
            end
            at = at + 1; writes = writes + 1;
        end
    end

    // ---- host: two-byte frames at one eighth of the clock
    reg [15:0] reply;
    task frame(input [7:0] first, input [7:0] second);
        integer bit_index;
        reg [15:0] word;
        begin
            word = {first, second};
            @(negedge clk); host_cs_n = 0;
            repeat (4) @(negedge clk);
            for (bit_index = 15; bit_index >= 0; bit_index = bit_index - 1) begin
                host_mosi = word[bit_index];
                repeat (4) @(negedge clk);
                reply[bit_index] = host_miso;
                host_sck = 1;
                repeat (4) @(negedge clk);
                host_sck = 0;
            end
            repeat (4) @(negedge clk);
            host_cs_n = 1;
            repeat (4) @(negedge clk);
        end
    endtask
    wire reply_busy = reply[15], reply_valid = reply[14], reply_overrun = reply[13], reply_full = reply[12],
         reply_ready = reply[11], reply_fault = reply[10];
    reg sampling = 0;

    initial begin
        $readmemh("image.hex", flash);
        $readmemh("requests.hex", requests);
        $readmemh("trace.hex", trace);
        for (index = 0; index < 2048; index = index + 1) dut.top.a_mem[index] = (index + 1) * 64'h9E3779B97F4A7C15;
        repeat (4) @(negedge clk);
        rst_n = 1;
        frame(0, 0);
        while (!reply_ready) begin
            if (reply_fault) begin $display("FAIL: the chip rejected the image"); $fatal; end
            frame(0, 0);
        end
        for (request = 0; request < `TB_REQUESTS; request = request + 1) begin
            if (requests[request][10]) begin            // full: a push must be refused and flagged
                if (trace[at][83:80] !== 4'd3) begin $display("FAIL: full out of order"); $fatal; end
                at = at + 1;
                frame(1, 0);
                frame(0, 0);
                if (!reply_full || !reply_overrun || reply_busy) begin $display("FAIL: push accepted while full"); $fatal; end
            end else if (requests[request][9]) begin
                if (trace[at][83:80] !== 4'd2) begin $display("FAIL: clear out of order"); $fatal; end
                at = at + 1;
                frame(3, 0);
                frame(0, 0);
                if (reply_valid || reply_full || reply_overrun) begin $display("FAIL: clear did not take effect"); $fatal; end
            end else begin
                if (requests[request][8] != sampling) begin
                    sampling = requests[request][8];
                    frame(4, {7'd0, sampling});
                end
                frame(1, requests[request][7:0]);
                frame(0, 0);
                while (reply_busy) frame(0, 0);
                if (!reply_valid || reply_overrun || trace[at][83:80] !== 4'd1 || trace[at][7:0] !== reply[7:0]) begin
                    $display("FAIL token %0d: result %0d expected %0d", tokens, reply[7:0], trace[at][7:0]);
                    $fatal;
                end
                at = at + 1; tokens = tokens + 1;
            end
        end
        if (at != `TB_TRACE) begin $display("FAIL: %0d trace lines were never produced", `TB_TRACE - at); $fatal; end
        $display("top level: %0d tokens and %0d activation writes match the reference machine; %0d clocks per token, %0d flash commands",
                 tokens, writes, busy_clocks / tokens, reads);
        $finish;
    end
endmodule
