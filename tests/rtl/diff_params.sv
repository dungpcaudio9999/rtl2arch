module fifo #(
    parameter int DEPTH = 8
) (
    input  logic [7:0] d_i,
    output logic [7:0] d_o
);
  assign d_o = d_i;
endmodule

module diff_params (
    input  logic [7:0] in_d,
    output logic [7:0] out_d
);
  logic [7:0] mid;
  fifo #(.DEPTH(16)) u_fifo_sm (.d_i(in_d), .d_o(mid));
  fifo #(.DEPTH(32)) u_fifo_lg (.d_i(mid), .d_o(out_d));
endmodule
