// Heddle 2 engine: executes a model image one instruction at a time.
//
// The engine owns no model-specific logic. It fetches eight-word instructions
// from the program store and runs vector loops over the weight store and the
// activation memory. vm.py defines the exact result of every instruction; this
// file must match it write for write. All three stores are synchronous: data
// for an address presented in one cycle arrives in the next enabled cycle.
// `enable` freezes the engine while a slower store, such as a serial flash
// chip, fetches the word asked for in the previous enabled cycle. `p_read` and
// `w_read` mark the cycles whose program or weight address is a real request.
//
// LANES values are processed per clock in the weight loops. Only LANES = 8 has
// been verified.
module heddle2_core #(
    parameter LANES = 8,
    parameter XW = 20                       // width of addresses and counts taken from instructions
) (
    input wire clk,
    input wire reset,
    input wire enable,                       // clock enable for all engine state
    input wire start,                        // ignored while busy or full
    input wire clear,                        // ignored while busy
    input wire [7:0] token,
    input wire sample,
    input wire [XW-1:0] cfg_context,         // positions the image supports
    input wire [30:0] cfg_seed,
    output reg busy,
    output reg valid,
    output reg [7:0] out_token,
    output wire full,
    output reg [XW-1:0] p_addr,
    output wire p_read,
    input wire [31:0] p_data,
    output reg [XW-1:0] w_addr,
    output wire w_read,
    input wire [2*LANES-1:0] w_data,
    output reg [XW-1:0] a_addr,
    output reg a_we,
    output reg [8*LANES-1:0] a_wdata,
    input wire [8*LANES-1:0] a_rdata
);
    localparam L = LANES, LB = $clog2(LANES), WBYTES = LANES / 4, WBB = $clog2(LANES / 4);
    localparam [3:0] OP_END = 0, OP_EMBED = 1, OP_ADD = 2, OP_MATVEC = 3, OP_DOT = 4, OP_MIX = 5, OP_EXPW = 6,
                     OP_SUM = 7, OP_RECIP = 8, OP_RSQRT = 9, OP_SCALE = 10, OP_COPY = 11, OP_OUT = 12;
    localparam [4:0] S_IDLE = 0, S_FETCH = 1, S_DECODE = 2, S_MUL = 3, S_EMBED = 4, S_EMBED_W = 5, S_ADD = 6,
                     S_MV = 7, S_MV_FIN = 8, S_DOT = 9, S_DOT_FIN = 10, S_MIX_W = 11, S_MIX = 12, S_MIX_FIN = 13,
                     S_EXP_MAX = 14, S_EXP = 15, S_SUM = 16, S_SCALAR = 17, S_SCALE = 18, S_COPY = 19, S_OUT = 20,
                     S_NEXT = 21;

    `include "heddle2_tables.vh"

    reg [4:0] state;
    reg [XW-1:0] pc, pos;
    reg [3:0] count;                         // fetch counter and small phase counter
    reg [3:0] op;
    reg flag;
    reg signed [15:0] imm;
    reg [XW-1:0] dst, pa, pb, n1, n2, n3;    // instruction operands
    reg [XW-1:0] i, j, ptr, wptr;            // loop counters and running addresses
    reg [XW-1:0] mul_x, mul_y, mul_p;        // shift-and-add address multiplier
    reg [8*L-1:0] hold;                      // first operand word, or the table word being assembled
    reg [8*L-1:0] collect;                   // results gathered until a whole word can be written
    reg signed [31:0] acc;
    reg signed [27:0] accv [0:L-1];
    reg [7:0] scale_m;
    reg [4:0] scale_e;
    reg signed [7:0] top;
    reg signed [8:0] best;
    reg have_best;
    reg [7:0] out_reg;
    reg [30:0] lfsr;

    assign full = pos >= cfg_context;
    assign p_read = state == S_FETCH && count < 4'd8;
    assign w_read = (state == S_EMBED && count < 4'd4) || (state == S_MV && j != n2)
                    || (state == S_OUT && count == 4'd0 && sample && pb != 0);

    // ---- shared arithmetic ------------------------------------------------
    function signed [7:0] clamp;             // to lo..127 where lo is 0 or -127
        input signed [31:0] value;
        input zero_floor;
        begin
            if (value > 32'sd127) clamp = 8'sd127;
            else if (zero_floor && value < 32'sd0) clamp = 8'sd0;
            else if (value < -32'sd127) clamp = -8'sd127;
            else clamp = value[7:0];
        end
    endfunction

    wire [4:0] shift = imm[4:0];
    wire signed [7:0] rd [0:L-1];            // bytes of the word being read
    wire signed [7:0] hd [0:L-1];            // bytes of the held word
    wire signed [8:0] mx [0:L-1], my [0:L-1];
    wire signed [17:0] product [0:L-1];
    wire signed [8:0] trit_term [0:L-1];
    wire [7:0] add_byte [0:L-1], scale_byte [0:L-1], mix_byte [0:L-1], exp_byte [0:L-1];
    wire signed [7:0] weight_now = hd[j[LB-1:0]];
    reg signed [31:0] tree;
    integer n;
    genvar g;
    generate
        for (g = 0; g < L; g = g + 1) begin : lane
            wire [XW-1:0] place = {i, {LB{1'b0}}} + g;          // position index of this byte in EXPW
            wire signed [8:0] gap = {top[7], top} - {rd[g][7], rd[g]};
            wire [6:0] decayed = pow2_table(gap[2:0]) >> gap[8:3];
            assign rd[g] = a_rdata[8*g +: 8];
            assign hd[g] = hold[8*g +: 8];
            assign mx[g] = op == OP_MIX ? {weight_now[7], weight_now} : op == OP_DOT ? {hd[g][7], hd[g]}
                                                                                     : {rd[g][7], rd[g]};
            assign my[g] = op == OP_SCALE ? {1'b0, scale_m} : {rd[g][7], rd[g]};
            assign product[g] = mx[g] * my[g];
            assign trit_term[g] = !w_data[2*g] ? 9'sd0 : w_data[2*g+1] ? -{rd[g][7], rd[g]} : {rd[g][7], rd[g]};
            assign add_byte[g] = clamp({{24{hd[g][7]}}, hd[g]} + {{24{rd[g][7]}}, rd[g]}, 1'b0);
            wire signed [31:0] product_wide = product[g];
            wire signed [31:0] mix_wide = accv[g];
            assign scale_byte[g] = clamp(product_wide >>> scale_e, 1'b0);
            assign mix_byte[g] = clamp(mix_wide >>> shift, 1'b0);
            assign exp_byte[g] = place <= pos ? {1'b0, decayed} : 8'd0;
        end
    endgenerate
    always @* begin
        tree = 32'sd0;
        for (n = 0; n < L; n = n + 1)
            tree = tree + (op == OP_MATVEC ? {{23{trit_term[n][8]}}, trit_term[n]}
                           : op == OP_SUM && !flag ? {{24{rd[n][7]}}, rd[n]} : {{14{product[n][17]}}, product[n]});
    end
    wire signed [31:0] acc_next = acc + tree;
    wire [7:0] result_byte = clamp(acc >>> shift, op == OP_MATVEC && flag);
    wire [8*L-1:0] result_word = {result_byte, collect[8*L-1:8]};

    // largest byte among positions 0..pos in the word being read
    reg signed [7:0] word_top;
    always @* begin
        word_top = top;
        for (n = 0; n < L; n = n + 1)
            if (({i, {LB{1'b0}}} + n) <= pos && rd[n] > word_top) word_top = rd[n];
    end

    // RECIP and RSQRT: normalize the accumulator to eight bits and look the mantissa up
    reg [5:0] acc_bits;
    always @* begin
        acc_bits = 6'd0;
        for (n = 0; n < 31; n = n + 1) if (acc[n]) acc_bits = n + 1;
    end
    wire root = op == OP_RSQRT;
    wire [5:0] norm_bits = root ? acc_bits + {5'd0, acc_bits[0]} : acc_bits;
    wire [31:0] acc_top = norm_bits >= 6'd8 ? $unsigned(acc) >> (norm_bits - 6'd8) : $unsigned(acc) << (6'd8 - norm_bits);
    wire [7:0] mantissa = root ? rsqrt_table(acc_top[7:0] - 8'd64) : recip_table(acc_top[6:0]);
    wire signed [16:0] scalar_shift = (root ? {11'd0, norm_bits[5:1]} : {10'd0, norm_bits}) + {imm[15], imm};
    wire positive = !acc[31] && acc != 32'sd0;

    // OUT: one logit per step, with optional sampler noise read from the weight store
    wire [WBB:0] noise_pick = lfsr[4:0] & (WBYTES - 1);
    wire signed [7:0] noise = w_data[8*noise_pick +: 8];
    wire signed [7:0] logit = rd[i[LB-1:0]];
    wire signed [8:0] score = {logit[7], logit} + (sample && pb != 0 ? {noise[7], noise} : 9'sd0);
    wire better = !have_best || score > best;
    wire [30:0] lfsr_next = {lfsr[25:0], lfsr[30:26] ^ lfsr[27:23]};

    // ---- store addresses (combinational from the state being executed) ------
    always @* begin
        p_addr = pc + count;
        w_addr = wptr;
        a_addr = ptr;
        a_we = 1'b0;
        a_wdata = hold;
        case (state)
            S_EMBED: w_addr = wptr + count;
            S_EMBED_W: begin a_addr = dst + i; a_we = 1'b1; end
            S_ADD: begin
                a_addr = count == 0 ? pa + i : count == 1 ? pb + i : dst + i;
                a_we = count == 2;
                for (n = 0; n < L; n = n + 1) a_wdata[8*n +: 8] = add_byte[n];
            end
            S_MV: a_addr = pa + j;
            S_MV_FIN, S_DOT_FIN: begin
                a_addr = dst + (i >> LB);
                a_we = &i[LB-1:0];
                a_wdata = result_word;
            end
            S_DOT: a_addr = count == 0 ? pa + j : ptr + j;
            S_MIX_W: a_addr = pa + (j >> LB);
            S_MIX: a_addr = ptr + i;
            S_MIX_FIN: begin
                a_addr = dst + i;
                a_we = 1'b1;
                for (n = 0; n < L; n = n + 1) a_wdata[8*n +: 8] = mix_byte[n];
            end
            S_EXP_MAX: a_addr = pa + i;
            S_EXP: begin
                a_addr = count == 0 ? pa + i : dst + i;
                a_we = count == 1;
                for (n = 0; n < L; n = n + 1) a_wdata[8*n +: 8] = exp_byte[n];
            end
            S_SUM: a_addr = pa + j;
            S_SCALE: begin
                a_addr = count == 0 ? pa + i : dst + i;
                a_we = count == 1;
                for (n = 0; n < L; n = n + 1) a_wdata[8*n +: 8] = scale_byte[n];
            end
            S_COPY: begin
                a_addr = count == 0 ? pa + i : ptr + i;
                a_we = count == 1;
                a_wdata = a_rdata;
            end
            S_OUT: begin
                a_addr = pa + (i >> LB);
                w_addr = pb + (lfsr[4:0] >> WBB);
            end
            default: ;
        endcase
    end

    // ---- control ------------------------------------------------------------
    wire last_i = i + 1'b1 == n1;
    wire last_result = i + 1'b1 == (op == OP_MATVEC ? n1 : n2);
    wire signed [16:0] scalar_clamped = scalar_shift < 0 ? 17'sd0 : scalar_shift > 31 ? 17'sd31 : scalar_shift;
    always @(posedge clk) begin
        if (reset) begin
            state <= S_IDLE;
            busy <= 1'b0;
            valid <= 1'b0;
            out_token <= 8'd0;
            out_reg <= 8'd0;
            pos <= {XW{1'b0}};
            pc <= {XW{1'b0}};
            count <= 4'd0;
            lfsr <= 31'd1;
            acc <= 32'sd0;
            scale_m <= 8'd0;
            scale_e <= 5'd0;
            have_best <= 1'b0;
        end else if (enable) case (state)
            S_IDLE: begin
                if (clear) begin
                    pos <= {XW{1'b0}};
                    lfsr <= cfg_seed;
                    out_reg <= 8'd0;
                    out_token <= 8'd0;
                    valid <= 1'b0;
                    acc <= 32'sd0;
                    scale_m <= 8'd0;
                    scale_e <= 5'd0;
                end else if (start && !full) begin
                    busy <= 1'b1;
                    valid <= 1'b0;
                    pc <= {XW{1'b0}};
                    count <= 4'd0;
                    state <= S_FETCH;
                end
            end
            S_FETCH: begin                   // word k arrives one cycle after its address
                count <= count + 4'd1;
                case (count)
                    4'd1: begin op <= p_data[3:0]; flag <= p_data[8]; imm <= p_data[31:16]; end
                    4'd2: dst <= p_data[XW-1:0];
                    4'd3: pa <= p_data[XW-1:0];
                    4'd4: pb <= p_data[XW-1:0];
                    4'd6: n1 <= p_data[XW-1:0];
                    4'd7: n2 <= p_data[XW-1:0];
                    4'd8: begin n3 <= p_data[XW-1:0]; pc <= pc + 8; state <= S_DECODE; end
                    default: ;
                endcase
            end
            S_DECODE: begin
                i <= {XW{1'b0}};
                j <= {XW{1'b0}};
                count <= 4'd0;
                acc <= op == OP_RECIP || op == OP_RSQRT ? acc : 32'sd0;
                ptr <= pb;
                wptr <= pb;
                top <= -8'sd128;
                have_best <= 1'b0;
                mul_p <= {XW{1'b0}};
                mul_x <= op == OP_EMBED ? (flag ? pos : {{(XW-8){1'b0}}, token}) : pos;
                mul_y <= op == OP_EMBED ? n1 : n2;
                for (n = 0; n < L; n = n + 1) accv[n] <= 28'sd0;
                case (op)
                    OP_END: begin
                        pos <= pos + 1'b1;
                        out_token <= out_reg;
                        valid <= 1'b1;
                        busy <= 1'b0;
                        state <= S_IDLE;
                    end
                    OP_EMBED: state <= S_MUL;
                    OP_COPY: state <= flag ? S_MUL : S_COPY;
                    OP_ADD: state <= S_ADD;
                    OP_MATVEC: state <= S_MV;
                    OP_DOT: state <= S_DOT;
                    OP_MIX: state <= S_MIX_W;
                    OP_EXPW: state <= S_EXP_MAX;
                    OP_SUM: state <= S_SUM;
                    OP_RECIP, OP_RSQRT: state <= S_SCALAR;
                    OP_SCALE: state <= S_SCALE;
                    OP_OUT: state <= S_OUT;
                    default: state <= S_NEXT;    // undefined opcodes are skipped
                endcase
                if (op == OP_COPY) ptr <= dst;
            end
            S_MUL: begin                     // mul_p = mul_x * mul_y, one bit of mul_y per clock
                if (mul_y == 0) begin
                    wptr <= pa + {mul_p[XW-3:0], 2'b00};   // EMBED: four weight words per activation word
                    ptr <= dst + mul_p;                    // COPY: per-position destination
                    state <= op == OP_EMBED ? S_EMBED : S_COPY;
                end else begin
                    if (mul_y[0]) mul_p <= mul_p + mul_x;
                    mul_x <= mul_x << 1;
                    mul_y <= mul_y >> 1;
                end
            end
            S_EMBED: begin                   // read four weight words into one activation word
                count <= count + 4'd1;
                if (count != 0) hold <= {w_data, hold[8*L-1:2*L]};
                if (count == 4) begin
                    count <= 4'd0;
                    wptr <= wptr + 4;
                    state <= S_EMBED_W;
                end
            end
            S_EMBED_W: begin
                i <= i + 1'b1;
                state <= last_i ? S_NEXT : S_EMBED;
            end
            S_ADD: begin
                count <= count == 2 ? 4'd0 : count + 4'd1;
                if (count == 1) hold <= a_rdata;
                if (count == 2) begin
                    i <= i + 1'b1;
                    if (last_i) state <= S_NEXT;
                end
            end
            S_MV: begin                      // one weight word and one activation word per clock
                j <= j + 1'b1;
                if (j != n2) wptr <= wptr + 1'b1;
                if (j != 0) acc <= acc_next;
                if (j == n2) state <= S_MV_FIN;
            end
            S_MV_FIN, S_DOT_FIN: begin       // shift, clamp and collect LANES results per word
                collect <= result_word;
                acc <= 32'sd0;
                j <= {XW{1'b0}};
                i <= i + 1'b1;
                ptr <= ptr + n3;
                count <= 4'd0;
                state <= last_result ? S_NEXT : state == S_MV_FIN ? S_MV : S_DOT;
            end
            S_DOT: begin                     // read the query word, then the stored word, then accumulate
                count <= count == 2 ? 4'd0 : count + 4'd1;
                if (count == 1) hold <= a_rdata;
                if (count == 2) begin
                    acc <= acc_next;
                    j <= j + 1'b1;
                    if (j + 1'b1 == n1) state <= S_DOT_FIN;
                end
            end
            S_MIX_W: begin                   // fetch the next word of attention weights
                count <= count + 4'd1;
                if (count == 1) begin
                    hold <= a_rdata;
                    count <= 4'd0;
                    state <= S_MIX;
                end
            end
            S_MIX: begin                     // LANES sums advance together, one stored vector word per step
                count <= count == 1 ? 4'd0 : 4'd1;
                if (count == 1) begin
                    for (n = 0; n < L; n = n + 1) accv[n] <= accv[n] + product[n];
                    j <= j + 1'b1;
                    ptr <= ptr + n3;
                    if (j + 1'b1 == n2) state <= S_MIX_FIN;
                    else if (&j[LB-1:0]) state <= S_MIX_W;
                end
            end
            S_MIX_FIN: begin
                for (n = 0; n < L; n = n + 1) accv[n] <= 28'sd0;
                j <= {XW{1'b0}};
                ptr <= pb;
                i <= i + 1'b1;
                state <= last_i ? S_NEXT : S_MIX_W;
            end
            S_EXP_MAX: begin                 // first pass: largest score among positions 0..pos
                count <= count == 1 ? 4'd0 : 4'd1;
                if (count == 1) begin
                    top <= word_top;
                    i <= i + 1'b1;
                    if (i + 1'b1 == (n1 >> LB)) begin
                        i <= {XW{1'b0}};
                        state <= S_EXP;
                    end
                end
            end
            S_EXP: begin                     // second pass: weights that halve every eight score steps
                count <= count == 1 ? 4'd0 : 4'd1;
                if (count == 1) begin
                    i <= i + 1'b1;
                    if (i + 1'b1 == (n1 >> LB)) state <= S_NEXT;
                end
            end
            S_SUM: begin
                j <= j + 1'b1;
                if (j != 0) acc <= acc_next;
                if (j == n1) state <= S_NEXT;
            end
            S_SCALAR: begin
                scale_m <= positive ? mantissa : 8'd0;
                scale_e <= positive ? scalar_clamped[4:0] : 5'd0;
                state <= S_NEXT;
            end
            S_SCALE, S_COPY: begin
                count <= count == 1 ? 4'd0 : 4'd1;
                if (count == 1) begin
                    i <= i + 1'b1;
                    if (last_i) state <= S_NEXT;
                end
            end
            S_OUT: begin
                count <= count == 1 ? 4'd0 : 4'd1;
                if (count == 1) begin
                    if (better) begin
                        best <= score;
                        out_reg <= i[7:0];
                        have_best <= 1'b1;
                    end
                    lfsr <= lfsr_next;
                    i <= i + 1'b1;
                    if (last_i) state <= S_NEXT;
                end
            end
            S_NEXT: begin
                count <= 4'd0;
                state <= S_FETCH;
            end
            default: state <= S_IDLE;
        endcase
    end
endmodule
