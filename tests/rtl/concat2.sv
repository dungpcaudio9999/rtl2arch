module drv_hi (
    output logic [3:0] hi
);
  assign hi = 4'hA;
endmodule

module drv_lo (
    output logic [3:0] lo
);
  assign lo = 4'h5;
endmodule

module sink_8 (
    input logic [7:0] d
);
endmodule

module concat2;
  logic [3:0] a_hi;
  logic [3:0] b_lo;

  drv_hi u_a (.hi(a_hi));
  drv_lo u_b (.lo(b_lo));
  sink_8 u_c (.d({a_hi, b_lo}));
endmodule
