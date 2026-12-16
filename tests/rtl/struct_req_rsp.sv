typedef struct packed {
  logic [31:0] addr;
  logic [31:0] wdata;
  logic        valid;
} axi_req_t;

typedef struct packed {
  logic [31:0] rdata;
  logic        ready;
} axi_rsp_t;

module s_master (
    input  logic     clk,
    output axi_req_t req_o,
    input  axi_rsp_t rsp_i
);
  assign req_o = '0;
endmodule

module s_slave (
    input  logic     clk,
    input  axi_req_t req_i,
    output axi_rsp_t rsp_o
);
  assign rsp_o = '0;
endmodule

module struct_req_rsp (
    input logic clk
);
  axi_req_t w_req;
  axi_rsp_t w_rsp;

  s_master u_master (
      .clk(clk),
      .req_o(w_req),
      .rsp_i(w_rsp)
  );
  s_slave u_slave (
      .clk(clk),
      .req_i(w_req),
      .rsp_o(w_rsp)
  );
endmodule
