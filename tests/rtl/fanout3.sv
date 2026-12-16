module irq_src (
    output logic irq_o
);
  assign irq_o = 1'b0;
endmodule

module irq_sink (
    input logic irq_i
);
endmodule

module fanout3;
  logic irq;

  irq_src  u_src (.irq_o(irq));
  irq_sink u_a   (.irq_i(irq));
  irq_sink u_b   (.irq_i(irq));
  irq_sink u_c   (.irq_i(irq));
endmodule
