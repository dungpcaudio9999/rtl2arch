module tie_target (
    input  logic       en,
    input  logic [3:0] mode,
    output logic       irq_o
);
  assign irq_o = en & mode[0];
endmodule

module tieoff;
  tie_target u_dma (
      .en(1'b0),
      .mode('0),
      .irq_o()
  );
endmodule
