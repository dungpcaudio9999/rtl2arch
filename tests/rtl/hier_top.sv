module leaf_a (
    input  logic [7:0] a,
    output logic [7:0] b
);
  assign b = a;
endmodule

module leaf_b (
    input  logic [7:0] x,
    output logic [7:0] y
);
  assign y = x;
endmodule

module subsys (
    input  logic [7:0] din,
    output logic [7:0] dout
);
  logic [7:0] mid;
  leaf_a u_la (.a(din), .b(mid));
  leaf_b u_lb (.x(mid), .y(dout));
endmodule

module hier_top (
    input  logic [7:0] top_in,
    output logic [7:0] top_out
);
  subsys u_sub (.din(top_in), .dout(top_out));
endmodule
