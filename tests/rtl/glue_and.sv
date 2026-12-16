module mod_a (
    output logic [7:0] a,
    output logic       en
);
  assign a  = 8'hAA;
  assign en = 1'b1;
endmodule

module mod_b (
    input logic [7:0] b
);
endmodule

module glue_and;
  logic [7:0] a;
  logic       en;
  logic [7:0] b;

  mod_a u_a (.a(a), .en(en));
  assign b = a & {8{en}};
  mod_b u_b (.b(b));
endmodule
