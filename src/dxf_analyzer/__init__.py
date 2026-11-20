"""Analiza rysunków DXF i PDF – wymiary gabarytowe elementu."""

from __future__ import annotations

import argparse
import csv
import glob
import json
import sys

from .analysis import analyze
from .pairs import analyze_drawing, group_files

__all__ = ["analyze", "main"]


def main() -> None:
    parser = argparse.ArgumentParser(prog="dxf-analyzer")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_an = sub.add_parser(
        "analyze", help="Analizuj rysunki DXF i/lub PDF (pliki o tej samej nazwie są parowane)"
    )
    p_an.add_argument("files", nargs="+")
    p_an.add_argument("--geometry", action="store_true", help="Dołącz geometrię segmentów")
    p_an.add_argument("--csv", action="store_true", help="Tabela CSV zamiast JSON")

    p_srv = sub.add_parser("serve", help="Uruchom serwer webowy")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8000)
    p_srv.add_argument("--reload", action="store_true")

    args = parser.parse_args()
    if args.cmd == "analyze":
        files = [f for pattern in args.files for f in (sorted(glob.glob(pattern)) or [pattern])]
        groups = group_files(files)
        geometry = args.geometry and not args.csv
        out = [analyze_drawing(name, g, lambda f: f, geometry) for name, g in sorted(groups.items())]
        if args.csv:
            _write_csv(out)
        else:
            json.dump(out[0] if len(out) == 1 else out, sys.stdout, indent=2, ensure_ascii=False)
            print()
    elif args.cmd == "serve":
        import uvicorn

        uvicorn.run("dxf_analyzer.api:app", host=args.host, port=args.port, reload=args.reload)


CSV_HEAD = [
    "rysunek", "X", "Y", "zrodlo", "wynik", "pewnosc", "zgodnosc",
    "dxf_X", "dxf_Y", "dxf_skala", "dxf_pewnosc",
    "pdf_X", "pdf_Y", "pdf_skala", "pdf_pewnosc", "ostrzezenia",
]  # fmt: skip


def csv_row(d: dict) -> list:
    def part(r: dict | None) -> list:
        if not r or "error" in r or not r.get("main_view_size"):
            return ["", "", "", ""]
        main = next((v for v in r["views"] if v["id"] == r["main_view_id"]), None)
        size = r["main_view_size"]
        scale = "z napisów" if r.get("read_mode") else (main["scale"] if main else "")
        return [size["x"], size["y"], scale, r["confidence"]]

    res = d["result"] or {}
    size = res.get("size") or {}
    agree = {True: "tak", False: "NIE", None: ""}[d["agreement"]]
    warnings = []
    for key in ("dxf", "pdf"):
        r = d[key]
        if r:
            msgs = [r["error"]] if "error" in r else r["warnings"]
            warnings += [f"{key.upper()}: {m}" for m in msgs]
    return [
        d["name"], size.get("x", ""), size.get("y", ""), res.get("source", ""),
        ("rozwinięcie" if res.get("is_blank") else "element") if res else "",
        d["confidence"] if d["confidence"] is not None else "", agree,
        *part(d["dxf"]), *part(d["pdf"]), " | ".join(warnings),
    ]  # fmt: skip


def _write_csv(results: list[dict]) -> None:
    w = csv.writer(sys.stdout, delimiter=";")
    w.writerow(CSV_HEAD)
    for d in results:
        w.writerow(csv_row(d))
