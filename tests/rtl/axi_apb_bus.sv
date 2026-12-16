module cpu_master (
    input  logic        clk,
    input  logic        rst_n,
    output logic        m_axi_awvalid,
    output logic [31:0] m_axi_awaddr,
    output logic [63:0] m_axi_wdata,
    input  logic        m_axi_awready,
    input  logic [63:0] m_axi_rdata,
    input  logic        m_axi_rvalid
);
  assign m_axi_awvalid = 1'b1;
  assign m_axi_awaddr  = 32'h0;
  assign m_axi_wdata   = 64'h0;
endmodule

module bus_xbar (
    input  logic        clk,
    input  logic        rst_n,
    input  logic        m_axi_awvalid,
    input  logic [31:0] m_axi_awaddr,
    input  logic [63:0] m_axi_wdata,
    output logic        m_axi_awready,
    output logic [63:0] m_axi_rdata,
    output logic        m_axi_rvalid,
    output logic        p_sel,
    output logic        p_enable,
    output logic [15:0] p_addr,
    output logic [31:0] p_wdata,
    input  logic [31:0] p_rdata,
    input  logic        p_ready
);
  assign m_axi_awready = 1'b1;
  assign m_axi_rdata   = 64'h0;
  assign m_axi_rvalid  = 1'b0;
  assign p_sel         = 1'b1;
  assign p_enable      = 1'b1;
  assign p_addr        = 16'h0;
  assign p_wdata       = 32'h0;
endmodule

module apb_uart (
    input  logic        clk,
    input  logic        rst_n,
    input  logic        p_sel,
    input  logic        p_enable,
    input  logic [15:0] p_addr,
    input  logic [31:0] p_wdata,
    output logic [31:0] p_rdata,
    output logic        p_ready
);
  assign p_rdata = 32'h0;
  assign p_ready = 1'b1;
endmodule

module axi_apb_bus (
    input logic clk,
    input logic rst_n
);
  logic        m_axi_awvalid;
  logic [31:0] m_axi_awaddr;
  logic [63:0] m_axi_wdata;
  logic        m_axi_awready;
  logic [63:0] m_axi_rdata;
  logic        m_axi_rvalid;

  logic        p_sel;
  logic        p_enable;
  logic [15:0] p_addr;
  logic [31:0] p_wdata;
  logic [31:0] p_rdata;
  logic        p_ready;

  cpu_master u_cpu (.*);
  bus_xbar u_xbar (.*);
  apb_uart u_uart (.*);
endmodule
