module src_drv (
    output logic [7:0] data_o
);
  assign data_o = 8'h55;
endmodule

module bbox (
    output logic [3:0] ext_o
);
  logic [7:0] w_data;
  src_drv u_src (.data_o(w_data));
  unknown_ip u_bb (
      .din(w_data[3:0]),
      .dout(ext_o)
  );
endmodule
