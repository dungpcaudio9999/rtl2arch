module producer (
    input  logic       clk,
    input  logic       rst_n,
    output logic [7:0] latest_ptr,
    output logic       first_beat
);
  assign latest_ptr = 8'h0;
  assign first_beat = 1'b1;
endmodule

module consumer (
    input logic       clk,
    input logic       rst_n,
    input logic [7:0] latest_ptr,
    input logic       first_beat
);
endmodule

module basic_2blocks (
    input logic clk,
    input logic rst_n
);
  logic [7:0] latest_ptr;
  logic       first_beat;

  producer u_prod (
      .clk(clk),
      .rst_n(rst_n),
      .latest_ptr(latest_ptr),
      .first_beat(first_beat)
  );

  consumer u_cons (
      .clk(clk),
      .rst_n(rst_n),
      .latest_ptr(latest_ptr),
      .first_beat(first_beat)
  );
endmodule
