interface axi_if;
  logic        awvalid;
  logic [31:0] awaddr;
  logic        awready;

  modport master(output awvalid, awaddr, input awready);
  modport slave(input awvalid, awaddr, output awready);
endinterface

module if_master (
    axi_if.master m_bus
);
  assign m_bus.awvalid = 1'b1;
  assign m_bus.awaddr  = 32'h1000;
endmodule

module if_slave (
    axi_if.slave s_bus
);
  assign s_bus.awready = 1'b1;
endmodule

module if_modport;
  axi_if u_axi ();
  if_master u_m (.m_bus(u_axi.master));
  if_slave  u_s (.s_bus(u_axi.slave));
endmodule
