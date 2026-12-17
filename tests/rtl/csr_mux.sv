// Register-file style block: N register instances share one decode/read-mux in the
// parent, plus a loop whose if-generate only instantiates for some indices.
module csr_reg (
    input  logic        clk_i,
    input  logic        rst_ni,
    input  logic [31:0] wr_data_i,
    input  logic        wr_en_i,
    output logic [31:0] rd_data_o
);
  always_ff @(posedge clk_i or negedge rst_ni)
    if (!rst_ni) rd_data_o <= '0;
    else if (wr_en_i) rd_data_o <= wr_data_i;
endmodule

module csr_cnt (
    input  logic        clk_i,
    input  logic        rst_ni,
    input  logic        inc_i,
    output logic [31:0] val_o
);
  always_ff @(posedge clk_i or negedge rst_ni)
    if (!rst_ni) val_o <= '0;
    else if (inc_i) val_o <= val_o + 32'd1;
endmodule

module csr_mux (
    input  logic        clk_i,
    input  logic        rst_ni,
    input  logic [1:0]  addr_i,
    input  logic [31:0] wdata_i,
    input  logic        we_i,
    output logic [31:0] rdata_o
);
  logic [31:0] q0, q1, q2, q3, d0, d1;
  logic [3:0]  we;
  logic [31:0] cnt [6];

  // Shared decode: next-state of each register depends on the others (as in ibex
  // mstatus/mepc). A naive collapse turns this into a register-to-register clique.
  always_comb begin
    d0 = q1 | wdata_i;
    d1 = q0 & q2 & wdata_i;
  end
  assign we = we_i ? (4'b1 << addr_i) : 4'b0;

  csr_reg u_r0 (.clk_i, .rst_ni, .wr_data_i(d0),      .wr_en_i(we[0]), .rd_data_o(q0));
  csr_reg u_r1 (.clk_i, .rst_ni, .wr_data_i(d1),      .wr_en_i(we[1]), .rd_data_o(q1));
  csr_reg u_r2 (.clk_i, .rst_ni, .wr_data_i(wdata_i), .wr_en_i(we[2]), .rd_data_o(q2));
  csr_reg u_r3 (.clk_i, .rst_ni, .wr_data_i(wdata_i), .wr_en_i(we[3]), .rd_data_o(q3));

  for (genvar i = 0; i < 6; i++) begin : gen_cnt
    if (i < 4) begin : gen_imp
      csr_cnt u_cnt (.clk_i, .rst_ni, .inc_i(we[i]), .val_o(cnt[i]));
    end else begin : gen_unimp
      assign cnt[i] = '0;
    end
  end

  always_comb begin
    unique case (addr_i)
      2'd0:    rdata_o = q0 ^ cnt[0];
      2'd1:    rdata_o = q1 ^ cnt[1];
      2'd2:    rdata_o = q2 ^ cnt[2];
      default: rdata_o = q3 ^ cnt[3];
    endcase
  end
endmodule
