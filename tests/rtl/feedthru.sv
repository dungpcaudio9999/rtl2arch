module feedthru (
    input  logic [7:0] ext_i,
    output logic [7:0] ext_o
);
  assign ext_o = ext_i;
endmodule
