module worker (
    input  logic din,
    output logic dout
);
  assign dout = din;
endmodule

module reducer (
    input  logic [7:0] vec_i,
    output logic [7:0] vec_o
);
  assign vec_o = vec_i;
endmodule

module gen_array (
    input  logic [7:0] in_bus,
    output logic [7:0] out_bus
);
  logic [7:0] mid;
  for (genvar i = 0; i < 8; i++) begin : gen_x
    worker u_y (
        .din(in_bus[i]),
        .dout(mid[i])
    );
  end
  reducer u_red (
      .vec_i(mid),
      .vec_o(out_bus)
  );
endmodule
