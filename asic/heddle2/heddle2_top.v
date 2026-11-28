// Heddle 2 chip top level: the engine executing a model image from a serial flash chip.
//
// The image is written once into an ordinary SPI flash chip beside this chip.
// After reset the top level reads the image header, then serves every program
// and weight read of the engine from the flash, stalling the engine while a
// word is in flight. Nothing is copied into RAM. Activation memory is the only
// on-chip memory. A host exchanges tokens over a second SPI port.
//
// Host frames are two bytes, mode 0, most significant bit first:
//   01 tt  push token tt and predict        02 xx  push the last result and predict
//   03 xx  clear the context                04 0s  set the sampler enable to s
//   anything else reads status only
// The reply is the status byte, then the last result. Status bits, 7 to 0:
// busy, valid, overrun, full, ready, fault, sampler enable, 0.
module heddle2_top #(
    parameter XW = 20,
    parameter AB = 11                        // log2 of the activation memory depth in words
) (
    input wire clk,
    input wire rst_n,
    input wire host_cs_n, input wire host_sck, input wire host_mosi, output wire host_miso,
    output reg flash_cs_n, output reg flash_sck, output wire flash_mosi, input wire flash_miso,
    output wire [5:0] status                 // busy, valid, full, ready, fault, sampler enable
);
    localparam LANES = 8;
    localparam [31:0] MAGIC = 32'h324C4448, LAYOUT = 32'h0008_0001;  // "HDL2"; version 1, eight lanes

    // ---- flash reader: command 03h, 24-bit address, sequential reads continue without a new command
    localparam [1:0] F_IDLE = 0, F_COMMAND = 1, F_DATA = 2, F_HOLD = 3;
    reg [1:0] f_state;
    reg [31:0] f_shift;
    reg [5:0] f_bits;
    reg [23:0] f_next;                       // byte address the flash will output next
    reg [31:0] rd_data;
    reg [2:0] rd_left;
    reg rd_done;
    reg rd_pending;
    reg [23:0] rd_addr;
    reg [2:0] rd_bytes;
    assign flash_mosi = f_shift[31];

    // ---- boot and bus state
    reg [3:0] boot;                          // 0..7 header words, 8 check, 9 clear, 10 ready, 15 fault
    reg [31:0] p_words;
    reg [XW-1:0] cfg_context;
    reg [30:0] cfg_seed;
    wire ready = boot == 4'd10, fault = boot == 4'd15;
    reg waiting;                             // the engine is stalled on a flash word
    reg which;                               // 0 program, 1 weights
    reg [31:0] p_data;
    reg [15:0] w_data;

    // ---- engine and activation memory
    wire busy, valid, full, a_we, p_read, w_read;
    wire [7:0] out_token;
    wire [XW-1:0] p_addr, w_addr, a_addr;
    wire [63:0] a_wdata;
    reg [63:0] a_rdata;
    reg [63:0] a_mem [0:(1<<AB)-1];
    reg start, clear, sample;
    reg [7:0] token;
    wire enable = !waiting;
    heddle2_core #(.LANES(LANES), .XW(XW)) engine (
        .clk(clk), .reset(!rst_n || boot < 4'd9 || fault), .enable(enable), .start(start), .clear(clear),
        .token(token), .sample(sample), .cfg_context(cfg_context), .cfg_seed(cfg_seed), .busy(busy), .valid(valid),
        .out_token(out_token), .full(full), .p_addr(p_addr), .p_read(p_read), .p_data(p_data),
        .w_addr(w_addr), .w_read(w_read), .w_data(w_data),
        .a_addr(a_addr), .a_we(a_we), .a_wdata(a_wdata), .a_rdata(a_rdata)
    );
    always @(posedge clk) if (enable) begin  // the memory waits with the engine
        a_rdata <= a_mem[a_addr[AB-1:0]];
        if (a_we) a_mem[a_addr[AB-1:0]] <= a_wdata;
    end
    wire [23:0] p_byte = 24'd32 + {p_addr[21:0], 2'b00};
    wire [23:0] w_byte = 24'd32 + {p_words[21:0], 2'b00} + {w_addr[22:0], 1'b0};

    // ---- host port: synchronize, then one two-byte frame per chip select
    reg [2:0] sck_s, cs_s;
    reg [1:0] mosi_s;
    reg [3:0] nbit;
    reg [14:0] rx;
    reg [7:0] tx;
    reg overrun;
    wire cs_start = cs_s[2] && !cs_s[1];
    wire sck_rise = !cs_s[1] && !sck_s[2] && sck_s[1];
    wire sck_fall = !cs_s[1] && sck_s[2] && !sck_s[1];
    wire [15:0] frame = {rx, mosi_s[1]};
    wire frame_done = sck_rise && nbit == 4'd15;
    wire [7:0] status_byte = {busy, valid, overrun, full, ready, fault, sample, 1'b0};
    wire wants_run = frame[15:8] == 8'd1 || frame[15:8] == 8'd2;
    wire can_run = ready && !busy && !full && !start;
    assign host_miso = tx[7];
    assign status = {busy, valid, full, ready, fault, sample};

    always @(posedge clk) begin
        rd_done <= 1'b0;
        if (!rst_n) begin
            f_state <= F_IDLE; flash_cs_n <= 1'b1; flash_sck <= 1'b0; f_shift <= 32'd0; f_bits <= 6'd0;
            rd_pending <= 1'b0; rd_left <= 3'd0; boot <= 4'd0; waiting <= 1'b0; which <= 1'b0;
            start <= 1'b0; clear <= 1'b0; sample <= 1'b0; token <= 8'd0; overrun <= 1'b0;
            sck_s <= 3'b000; cs_s <= 3'b111; mosi_s <= 2'b00; nbit <= 4'd0; rx <= 15'd0; tx <= 8'd0;
            p_words <= 32'd0; cfg_context <= {XW{1'b0}}; cfg_seed <= 31'd1; p_data <= 32'd0; w_data <= 16'd0;
        end else begin
            // -- flash reader
            case (f_state)
                F_IDLE: begin
                    flash_cs_n <= 1'b1;
                    flash_sck <= 1'b0;
                    if (rd_pending && flash_cs_n) begin   // chip select has been high for a full clock
                        flash_cs_n <= 1'b0;
                        f_shift <= {8'h03, rd_addr};
                        f_bits <= 6'd32;
                        f_state <= F_COMMAND;
                    end
                end
                F_COMMAND: begin
                    flash_sck <= !flash_sck;
                    if (flash_sck) begin                  // falling edge: next command bit
                        f_shift <= {f_shift[30:0], 1'b0};
                        f_bits <= f_bits - 6'd1;
                        if (f_bits == 6'd1) begin
                            f_next <= rd_addr;
                            f_bits <= 6'd8;
                            f_state <= F_DATA;
                        end
                    end
                end
                F_DATA: begin
                    flash_sck <= !flash_sck;
                    if (!flash_sck) f_shift <= {f_shift[30:0], flash_miso};   // rising edge: sample
                    else begin
                        f_bits <= f_bits - 6'd1;
                        if (f_bits == 6'd1) begin         // a whole byte, least significant byte first
                            rd_data <= {f_shift[7:0], rd_data[31:8]};
                            f_next <= f_next + 24'd1;
                            rd_left <= rd_left - 3'd1;
                            f_bits <= 6'd8;
                            if (rd_left == 3'd1) begin
                                rd_done <= 1'b1;
                                rd_pending <= 1'b0;
                                f_state <= F_HOLD;
                            end
                        end
                    end
                end
                F_HOLD: begin                             // selected and paused between sequential reads
                    flash_sck <= 1'b0;
                    if (rd_pending && !rd_done) begin
                        if (rd_addr == f_next) begin f_bits <= 6'd8; f_state <= F_DATA; end
                        else begin flash_cs_n <= 1'b1; f_state <= F_IDLE; end
                    end
                end
            endcase

            // -- boot: read the eight header words, check them, clear the engine once
            start <= 1'b0;
            clear <= 1'b0;
            if (boot < 4'd8) begin
                if (!rd_pending && !rd_done) begin
                    rd_pending <= 1'b1; rd_addr <= {18'd0, boot[2:0], 2'b00}; rd_bytes <= 3'd4; rd_left <= 3'd4;
                end
                if (rd_done) begin
                    boot <= boot + 4'd1;
                    case (boot[2:0])
                        3'd0: if (rd_data != MAGIC) boot <= 4'd15;
                        3'd1: if (rd_data != LAYOUT) boot <= 4'd15;
                        3'd2: p_words <= rd_data;
                        3'd4: if (rd_data > (32'd1 << AB)) boot <= 4'd15;   // needs more activation memory
                        3'd5: cfg_seed <= rd_data[30:0];
                        3'd6: cfg_context <= {{(XW-16){1'b0}}, rd_data[31:16]};
                        default: ;
                    endcase
                end
            end else if (boot == 4'd8) boot <= 4'd9;
            else if (boot == 4'd9) begin clear <= 1'b1; boot <= 4'd10; end

            // -- engine reads served from the flash
            if (ready && enable && (p_read || w_read)) begin
                waiting <= 1'b1;
                which <= w_read;
                rd_pending <= 1'b1;
                rd_addr <= w_read ? w_byte : p_byte;
                rd_bytes <= w_read ? 3'd2 : 3'd4;
                rd_left <= w_read ? 3'd2 : 3'd4;
            end
            if (ready && waiting && rd_done) begin
                waiting <= 1'b0;
                if (which) w_data <= rd_data[31:16]; else p_data <= rd_data;
            end

            // -- host port
            sck_s <= {sck_s[1:0], host_sck};
            cs_s <= {cs_s[1:0], host_cs_n};
            mosi_s <= {mosi_s[0], host_mosi};
            if (cs_start) begin
                nbit <= 4'd0;
                tx <= status_byte;
                overrun <= 1'b0;                          // reading the flag at the start of a frame clears it
            end else if (sck_rise) begin
                rx <= frame[14:0];
                nbit <= nbit + 4'd1;
            end
            if (sck_fall) tx <= nbit == 4'd8 ? out_token : {tx[6:0], 1'b0};
            if (frame_done) begin
                if (wants_run) begin
                    if (can_run) begin
                        start <= 1'b1;
                        token <= frame[15:8] == 8'd1 ? frame[7:0] : out_token;
                    end else overrun <= 1'b1;
                end else if (frame[15:8] == 8'd3) begin
                    if (ready && !busy) clear <= 1'b1; else overrun <= 1'b1;
                end else if (frame[15:8] == 8'd4) sample <= frame[0];
            end
        end
    end
    wire _unused = &{1'b0, rd_bytes, p_words[31:22]};
endmodule

// Tiny Tapeout pin wrapper. Host SPI on the dedicated pins, flash on the bidirectional
// pins in the positions of the shuttle's usual flash module.
module tt_um_heddle2 (
    input wire [7:0] ui_in, output wire [7:0] uo_out,
    input wire [7:0] uio_in, output wire [7:0] uio_out, output wire [7:0] uio_oe,
    input wire ena, input wire clk, input wire rst_n
);
    wire host_miso, flash_cs_n, flash_sck, flash_mosi;
    wire [5:0] status;
    heddle2_top top (
        .clk(clk), .rst_n(rst_n && ena),
        .host_cs_n(ui_in[0]), .host_sck(ui_in[1]), .host_mosi(ui_in[2]), .host_miso(host_miso),
        .flash_cs_n(flash_cs_n), .flash_sck(flash_sck), .flash_mosi(flash_mosi), .flash_miso(uio_in[2]),
        .status(status)
    );
    assign uo_out = {1'b0, status, host_miso};            // uo[0] host MISO, uo[6:1] status
    assign uio_out = {4'b0000, flash_sck, 1'b0, flash_mosi, flash_cs_n};
    assign uio_oe = {4'b0000, ena, 1'b0, ena, ena};       // uio[0] CS, uio[1] MOSI, uio[2] MISO in, uio[3] SCK
    wire _unused = &{1'b0, ui_in[7:3], uio_in[7:3], uio_in[1:0]};
endmodule
