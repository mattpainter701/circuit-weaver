// Every activation write and every result of the engine must equal the reference machine's, in order.
`include "tb_params.vh"
module core_tb;
    localparam LANES = 8, XW = 20;
    wire [XW-1:0] positions = `TB_CONTEXT;
    reg clk = 0, reset = 1, start = 0, clear = 0, sample = 0;
    reg [7:0] token = 0;
    wire busy, valid, full, a_we;
    wire [7:0] out_token;
    wire [XW-1:0] p_addr, w_addr, a_addr;
    wire [63:0] a_wdata;
    reg [31:0] p_data;
    reg [15:0] w_data;
    reg [63:0] a_rdata;
    reg [31:0] p_mem [0:`TB_P_WORDS-1];
    reg [15:0] w_mem [0:`TB_W_WORDS-1];
    reg [63:0] a_mem [0:`TB_A_WORDS-1];
    reg [11:0] requests [0:`TB_REQUESTS-1];
    reg [83:0] trace [0:`TB_TRACE-1];
    heddle2_core dut (                     // default parameters, so the gate netlist can be dropped in
        .clk(clk), .reset(reset), .enable(1'b1), .start(start), .clear(clear), .token(token), .sample(sample),
        .cfg_context(positions), .cfg_seed(`TB_SEED), .busy(busy), .valid(valid), .out_token(out_token),
        .full(full), .p_addr(p_addr), .p_read(), .p_data(p_data), .w_addr(w_addr), .w_read(), .w_data(w_data),
        .a_addr(a_addr), .a_we(a_we), .a_wdata(a_wdata), .a_rdata(a_rdata)
    );
    always #5 clk = !clk;
    integer at = 0, request, writes = 0, tokens = 0, clocks = 0, index;
    always @(posedge clk) begin               // synchronous stores; activation memory starts with the noise pattern
        p_data <= p_mem[p_addr];
        w_data <= w_mem[w_addr];
        a_rdata <= a_mem[a_addr];
        if (busy) clocks = clocks + 1;
        if (a_we) begin
            a_mem[a_addr] <= a_wdata;
            if (trace[at][83:80] !== 4'd0 || trace[at][79:64] !== a_addr[15:0] || trace[at][63:0] !== a_wdata) begin
                $display("FAIL write %0d (trace line %0d): address %h data %h, expected %h %h",
                         writes, at, a_addr, a_wdata, trace[at][79:64], trace[at][63:0]);
                $fatal;
            end
            at = at + 1; writes = writes + 1;
        end
    end
    initial begin
        $readmemh("p.hex", p_mem);
        $readmemh("w.hex", w_mem);
        $readmemh("requests.hex", requests);
        $readmemh("trace.hex", trace);
        for (index = 0; index < `TB_A_WORDS; index = index + 1) a_mem[index] = (index + 1) * 64'h9E3779B97F4A7C15;
        repeat (3) @(negedge clk);
        reset = 0;
        @(negedge clk); clear = 1; @(negedge clk); clear = 0;
        for (request = 0; request < `TB_REQUESTS; request = request + 1) begin
            if (requests[request][10]) begin  // the context is full: a start must be refused
                if (!full || trace[at][83:80] !== 4'd3) begin $display("FAIL: expected a full context"); $fatal; end
                at = at + 1;
                start = 1; @(negedge clk); start = 0;
                repeat (3) @(negedge clk);
                if (busy) begin $display("FAIL: a start was accepted while full"); $fatal; end
            end else if (requests[request][9]) begin
                if (trace[at][83:80] !== 4'd2) begin $display("FAIL: clear out of order"); $fatal; end
                at = at + 1;
                clear = 1; @(negedge clk); clear = 0; @(negedge clk);
                if (valid || full) begin $display("FAIL: clear left a result or a full context"); $fatal; end
            end else begin
                token = requests[request][7:0]; sample = requests[request][8]; start = 1;
                @(negedge clk);
                start = 0;
                while (busy) @(negedge clk);
                if (!valid || trace[at][83:80] !== 4'd1 || trace[at][7:0] !== out_token) begin
                    $display("FAIL token %0d: result %0d expected %0d (trace line %0d)", tokens, out_token, trace[at][7:0], at);
                    $fatal;
                end
                at = at + 1; tokens = tokens + 1;
            end
        end
        if (at != `TB_TRACE) begin $display("FAIL: %0d trace lines were never produced", `TB_TRACE - at); $fatal; end
        $display("engine: %0d tokens and %0d activation writes match the reference machine, %0d clocks per token",
                 tokens, writes, clocks / tokens);
        $finish;
    end
endmodule
