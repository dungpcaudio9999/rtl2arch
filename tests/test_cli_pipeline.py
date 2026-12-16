"""End-to-end CLI, filelist, hierarchy drill-down, IR caching, and report tests."""

from __future__ import annotations

from pathlib import Path

from lxml import etree

from rtl2arch.cli import main

RTL_DIR = Path(__file__).resolve().parent / "rtl"


def test_cli_filelist_and_cache(tmp_path: Path, capsys) -> None:
    out_dir = tmp_path / "out"
    rc = main(
        [
            "-f",
            str(RTL_DIR / "filelist_demo.f"),
            "--top",
            "filelist_top",
            "--out",
            str(out_dir),
            "--list-instances",
            "--netlistsvg",
        ]
    )
    assert rc == 0
    captured = capsys.readouterr().out
    assert "u_d: fl_drv" in captured
    assert "u_r: fl_rcv" in captured
    assert "cache=miss" in captured

    assert (out_dir / "ir" / "filelist_top.json").is_file()
    assert (out_dir / "filelist_top.svg").is_file()
    assert (out_dir / "filelist_top.drawio").is_file()
    assert (out_dir / "filelist_top.netlistsvg.json").is_file()
    assert (out_dir / "report.md").is_file()

    # Second run should hit cache
    rc2 = main(
        [
            "-f",
            str(RTL_DIR / "filelist_demo.f"),
            "--top",
            "filelist_top",
            "--out",
            str(out_dir),
        ]
    )
    assert rc2 == 0
    assert "cache=hit" in capsys.readouterr().out


def test_cli_hierarchy_depth_and_drilldown_links(tmp_path: Path) -> None:
    out_dir = tmp_path / "hier_out"
    rc = main(
        [
            str(RTL_DIR / "hier_top.sv"),
            "--top",
            "hier_top",
            "--depth",
            "2",
            "--out",
            str(out_dir),
        ]
    )
    assert rc == 0
    assert (out_dir / "hier_top.svg").is_file()
    assert (out_dir / "subsys.svg").is_file()
    assert (out_dir / "hier_top.drawio").is_file()
    assert (out_dir / "subsys.drawio").is_file()

    svg_root = etree.fromstring((out_dir / "hier_top.svg").read_bytes())
    links = svg_root.xpath("//svg:a/@xlink:href", namespaces={
        "svg": "http://www.w3.org/2000/svg",
        "xlink": "http://www.w3.org/1999/xlink",
    })
    assert "subsys.svg" in links

    dio_root = etree.fromstring((out_dir / "hier_top.drawio").read_bytes())
    dio_links = dio_root.xpath("//UserObject/@link")
    assert "subsys.drawio" in dio_links


def test_cli_from_ir(tmp_path: Path) -> None:
    golden = Path(__file__).resolve().parent / "golden" / "axi_apb_bus.json"
    out_dir = tmp_path / "from_ir_out"
    rc = main(["--from-ir", str(golden), "--out", str(out_dir)])
    assert rc == 0
    assert (out_dir / "axi_apb_bus.svg").is_file()
    assert (out_dir / "axi_apb_bus.drawio").is_file()
    assert (out_dir / "report.md").is_file()
