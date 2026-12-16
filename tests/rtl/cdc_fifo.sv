module src_dom (
    input  logic       clk_a,
    input  logic       rst_a_n,
    output logic [7:0] data_a,
    output logic       fast_flag
);
  assign data_a    = 8'h11;
  assign fast_flag = 1'b1;
endmodule

module async_fifo (
    input  logic       clk_a,
    input  logic       rst_a_n,
    input  logic       clk_b,
    input  logic       rst_b_n,
    input  logic [7:0] din,
    output logic [7:0] dout
);
  assign dout = din;
endmodule

module dst_dom (
    input logic       clk_b,
    input logic       rst_b_n,
    input logic [7:0] data_b,
    input logic       fast_flag_i
);
endmodule

module cdc_fifo (
    input logic clk_a,
    input logic rst_a_n,
    input logic clk_b,
    input logic rst_b_n
);
  logic [7:0] w_a, w_b;
  logic       w_cdc_sig;

  src_dom u_src (
      .clk_a(clk_a),
      .rst_a_n(rst_a_n),
      .data_a(w_a),
      .fast_flag(w_cdc_sig)
  );
  async_fifo u_afifo (
      .clk_a(clk_a),
      .rst_a_n(rst_a_n),
      .clk_b(clk_b),
      .rst_b_n(rst_b_n),
      .din(w_a),
      .dout(w_b)
  );
  dst_dom u_dst (
      .clk_b(clk_b),
      .rst_b_n(rst_b_n),
      .data_b(w_b),
      .fast_flag_i(w_cdc_sig)
  );
endmodule
