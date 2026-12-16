`include "defs.svh"
module fl_drv (
    input  logic               clk,
    output logic [`DATA_W-1:0] data_o
);
  assign data_o = '0;
endmodule

module fl_rcv (
    input logic               clk,
    input logic [`DATA_W-1:0] data_i
);
endmodule

module filelist_top (
    input logic clk
);
  logic [`DATA_W-1:0] bus;
  fl_drv u_d (.clk(clk), .data_o(bus));
  fl_rcv u_r (.clk(clk), .data_i(bus));
endmodule
