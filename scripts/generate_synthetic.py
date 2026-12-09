"""Generador reproducible de datos sintéticos independientes (para pruebas funcionales y benchmark).

Genera:
1. data/synthetic/functional_rows.xlsx + functional_ground_truth.json:
   Filas sintéticas etiquetadas 'SINTETICO-*' que incluyen casos con TODOS los
   datos explícitos (demostrando el camino RESUELTA bajo política provisional),
   casos con acabado vacío válido, sets completos con material explícito, y
   formatos variados (cabecera desplazada, alias de columnas).
2. data/synthetic/benchmark_1000.xlsx (o N filas configurable):
   Dataset variado con semilla fija para benchmark real de 1.000 filas.
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path
from typing import Any

import openpyxl

from src.config_loader import PROJECT_ROOT

SYNTHETIC_DIR = PROJECT_ROOT / "data" / "synthetic"


def generate_functional_fixtures(output_dir: Path = SYNTHETIC_DIR) -> tuple[Path, Path]:
    """Crea un XLSX sintético independiente y su ground truth manual para demostrar RESUELTA y formatos variados."""
    output_dir.mkdir(parents=True, exist_ok=True)
    xlsx_path = output_dir / "functional_rows.xlsx"
    gt_path = output_dir / "functional_ground_truth.json"

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "MTO_SINTETICO"

    # Cabecera desplazada (fila 3) y alias con tildes/espacios para probar detección robusta
    ws.append(["MTO SINTETICO INDEPENDIENTE - DEMO CAMINO RESUELTA"])
    ws.append([None, None, None, None, None, None])
    ws.append(["Posición", "Descripción Material", "Material", "Dimensión", "Cantidad", "Unidad"])

    rows_data: list[tuple[Any, ...]] = [
        # Fila 4: Tornillo completo con acabado explícito -> RESUELTA
        (
            "SINTETICO-01",
            "Tornillo hexagonal acero DIN 933 M16 x 60 mm, 8.8, cincado",
            "acero",
            "M16x60",
            120,
            "uds",
        ),
        # Fila 5: Tornillo completo SIN acabado (vacío válido) -> RESUELTA
        (
            "SINTETICO-02",
            "HEX BOLT stainless steel DIN 931 M12x50 mm, A4-70",
            "stainless steel",
            "M12x50",
            80,
            "uds",
        ),
        # Fila 6: Tuerca completa con calidad 8 (válida solo en tuercas) y longitud N/A -> RESUELTA
        (
            "SINTETICO-03",
            "Tuerca hexagonal acero DIN 934 M20, calidad 8, HDG",
            "acero",
            "M20",
            200,
            "uds",
        ),
        # Fila 7: Arandela completa con material explícito, 200HV, longitud N/A, sin acabado -> RESUELTA
        (
            "SINTETICO-04",
            "Arandela plana acero inoxidable DIN 125 A M16, 200HV",
            "acero inoxidable",
            "M16",
            300,
            "uds",
        ),
        # Fila 8: Set completo con material, calidad, norma, medida, longitud mm y multiplicidades explícitas -> 2 RESUELTA
        (
            "SINTETICO-05",
            "Tornillo acero DIN 931 M16x80 mm 10.9 con 2 tuercas acero DIN 934 M16 calidad 10",
            "acero",
            "M16x80",
            50,
            "uds",
        ),
        # Fila 9: Espárrago en pulgadas con longitud explícita en pulgadas (") y material acero -> RESUELTA
        (
            "SINTETICO-06",
            "STUD BOLT steel 3/4\" X 5\" ASTM A193 GR B7",
            "steel",
            "3/4\" X 5\"",
            40,
            "uds",
        ),
        # Fila 10: Caso bloqueado intencional (calidad 8 en tornillo = RULE_VIOLATION + falta material)
        (
            "SINTETICO-07",
            "Tornillo DIN 933 M10x30 mm, 8, pavonado",
            "8",
            "M10x30",
            60,
            "uds",
        ),
        # Fila 11: Tuerca con brida DIN 6923 -> EN 1661, acero, calidad 10, dacromet -> RESUELTA
        (
            "SINTETICO-08",
            "Tuerca con brida acero DIN 6923 M12, calidad 10, dacromet",
            "acero",
            "M12",
            150,
            "uds",
        ),
    ]
    for r in rows_data:
        ws.append(list(r))

    wb.save(xlsx_path)
    wb.close()

    gt = {
        "dataset_name": "synthetic_functional_8_rows",
        "policy_version": "0.1.0-provisional",
        "rules_version": "1.0.0",
        "review_status": "verificado_sintetico",
        "description": "Filas sintéticas independientes etiquetadas SINTETICO-* con todos los atributos explícitos para demostrar el camino RESUELTA y casos de control.",
        "rows": [
            {
                "row_number": 4,
                "item": "SINTETICO-01",
                "sheet": "MTO_SINTETICO",
                "expected_components": [
                    {
                        "gt_component_id": "SIN01_C1",
                        "role": "primary",
                        "evidence_keywords": ["Tornillo", "DIN 933"],
                        "nombre": "TORNILLO",
                        "material": "AC",
                        "calidad": "8.8",
                        "grupo_calidad": "G5",
                        "medida": "M16",
                        "longitud": "60",
                        "unidad_longitud": "mm",
                        "norma": "ISO 4017",
                        "acabado": "CINCADO",
                        "multiplicador": 1.0,
                        "cantidad_final": 120.0,
                        "expected_status": "RESUELTA",
                        "certainty": "inequivoco",
                        "source_basis": "regla_oficial",
                        "justification": "Todos los atributos obligatorios y material explícitos.",
                        "uncertain_attributes": [],
                    }
                ],
            },
            {
                "row_number": 5,
                "item": "SINTETICO-02",
                "sheet": "MTO_SINTETICO",
                "expected_components": [
                    {
                        "gt_component_id": "SIN02_C1",
                        "role": "primary",
                        "evidence_keywords": ["BOLT", "DIN 931"],
                        "nombre": "TORNILLO",
                        "material": "INOX",
                        "calidad": "A4-70",
                        "grupo_calidad": "G3",
                        "medida": "M12",
                        "longitud": "50",
                        "unidad_longitud": "mm",
                        "norma": "ISO 4014",
                        "acabado": "",
                        "multiplicador": 1.0,
                        "cantidad_final": 80.0,
                        "expected_status": "RESUELTA",
                        "certainty": "inequivoco",
                        "source_basis": "regla_oficial",
                        "justification": "Acabado vacío válido, stainless steel -> INOX.",
                        "uncertain_attributes": [],
                    }
                ],
            },
            {
                "row_number": 6,
                "item": "SINTETICO-03",
                "sheet": "MTO_SINTETICO",
                "expected_components": [
                    {
                        "gt_component_id": "SIN03_C1",
                        "role": "primary",
                        "evidence_keywords": ["Tuerca", "DIN 934"],
                        "nombre": "TUERCA",
                        "material": "AC",
                        "calidad": "8",
                        "grupo_calidad": "G8",
                        "medida": "M20",
                        "longitud": "N/A",
                        "unidad_longitud": None,
                        "norma": "ISO 4032",
                        "acabado": "GALVANIZADO EN CALIENTE",
                        "multiplicador": 1.0,
                        "cantidad_final": 200.0,
                        "expected_status": "RESUELTA",
                        "certainty": "inequivoco",
                        "source_basis": "regla_oficial",
                        "justification": "Calidad 8 (G8) válida en tuercas, longitud N/A, HDG -> GALVANIZADO EN CALIENTE.",
                        "uncertain_attributes": [],
                    }
                ],
            },
            {
                "row_number": 7,
                "item": "SINTETICO-04",
                "sheet": "MTO_SINTETICO",
                "expected_components": [
                    {
                        "gt_component_id": "SIN04_C1",
                        "role": "primary",
                        "evidence_keywords": ["Arandela", "DIN 125 A"],
                        "nombre": "ARANDELA",
                        "material": "INOX",
                        "calidad": "200HV",
                        "grupo_calidad": "G13",
                        "medida": "M16",
                        "longitud": "N/A",
                        "unidad_longitud": None,
                        "norma": "ISO 7089",
                        "acabado": "",
                        "multiplicador": 1.0,
                        "cantidad_final": 300.0,
                        "expected_status": "RESUELTA",
                        "certainty": "inequivoco",
                        "source_basis": "regla_oficial",
                        "justification": "DIN 125 A -> ISO 7089, acero inoxidable -> INOX, 200HV (G13).",
                        "uncertain_attributes": [],
                    }
                ],
            },
            {
                "row_number": 8,
                "item": "SINTETICO-05",
                "sheet": "MTO_SINTETICO",
                "expected_components": [
                    {
                        "gt_component_id": "SIN05_C1",
                        "role": "primary",
                        "evidence_keywords": ["Tornillo", "DIN 931"],
                        "nombre": "TORNILLO",
                        "material": "AC",
                        "calidad": "10.9",
                        "grupo_calidad": "G6",
                        "medida": "M16",
                        "longitud": "80",
                        "unidad_longitud": "mm",
                        "norma": "ISO 4014",
                        "acabado": "",
                        "multiplicador": 1.0,
                        "cantidad_final": 50.0,
                        "expected_status": "RESUELTA",
                        "certainty": "inequivoco",
                        "source_basis": "regla_oficial",
                        "justification": "Set con todos los atributos locales explícitos.",
                        "uncertain_attributes": [],
                    },
                    {
                        "gt_component_id": "SIN05_C2",
                        "role": "secondary",
                        "evidence_keywords": ["tuercas", "DIN 934"],
                        "nombre": "TUERCA",
                        "material": "AC",
                        "calidad": "10",
                        "grupo_calidad": "G9",
                        "medida": "M16",
                        "longitud": "N/A",
                        "unidad_longitud": None,
                        "norma": "ISO 4032",
                        "acabado": "",
                        "multiplicador": 2.0,
                        "cantidad_final": 100.0,
                        "expected_status": "RESUELTA",
                        "certainty": "inequivoco",
                        "source_basis": "regla_oficial",
                        "justification": "2 tuercas acero DIN 934 M16 calidad 10 -> 50x2=100.",
                        "uncertain_attributes": [],
                    },
                ],
            },
            {
                "row_number": 9,
                "item": "SINTETICO-06",
                "sheet": "MTO_SINTETICO",
                "expected_components": [
                    {
                        "gt_component_id": "SIN06_C1",
                        "role": "primary",
                        "evidence_keywords": ["STUD BOLT", "A193"],
                        "nombre": "ESPARRAGO",
                        "material": "AC",
                        "calidad": "B7",
                        "grupo_calidad": None,
                        "medida": '3/4"',
                        "longitud": "5",
                        "unidad_longitud": '"',
                        "norma": "ASTM A193",
                        "acabado": "",
                        "multiplicador": 1.0,
                        "cantidad_final": 40.0,
                        "expected_status": "RESUELTA",
                        "certainty": "inequivoco",
                        "source_basis": "regla_oficial",
                        "justification": "Espárrago en pulgadas con unidad de longitud explícita (\").",
                        "uncertain_attributes": [],
                    }
                ],
            },
            {
                "row_number": 10,
                "item": "SINTETICO-07",
                "sheet": "MTO_SINTETICO",
                "expected_components": [
                    {
                        "gt_component_id": "SIN07_C1",
                        "role": "primary",
                        "evidence_keywords": ["Tornillo", "DIN 933"],
                        "nombre": "TORNILLO",
                        "material": None,
                        "calidad": "8",
                        "grupo_calidad": "G8",
                        "medida": "M10",
                        "longitud": "30",
                        "unidad_longitud": "mm",
                        "norma": "ISO 4017",
                        "acabado": "PAVONADO",
                        "multiplicador": 1.0,
                        "cantidad_final": 60.0,
                        "expected_status": "REVISION_MANUAL",
                        "certainty": "inequivoco",
                        "source_basis": "regla_oficial",
                        "justification": "Calidad 8 (G8) solo aplica a tuercas (RULE_VIOLATION) + material ausente.",
                        "uncertain_attributes": [],
                    }
                ],
            },
            {
                "row_number": 11,
                "item": "SINTETICO-08",
                "sheet": "MTO_SINTETICO",
                "expected_components": [
                    {
                        "gt_component_id": "SIN08_C1",
                        "role": "primary",
                        "evidence_keywords": ["Tuerca", "DIN 6923"],
                        "nombre": "TUERCA",
                        "material": "AC",
                        "calidad": "10",
                        "grupo_calidad": "G9",
                        "medida": "M12",
                        "longitud": "N/A",
                        "unidad_longitud": None,
                        "norma": "EN 1661",
                        "acabado": "DACROMET",
                        "multiplicador": 1.0,
                        "cantidad_final": 150.0,
                        "expected_status": "RESUELTA",
                        "certainty": "inequivoco",
                        "source_basis": "regla_oficial",
                        "justification": "DIN 6923 -> EN 1661, calidad 10 (G9) en tuerca, DACROMET.",
                        "uncertain_attributes": [],
                    }
                ],
            },
        ],
    }
    gt_path.write_text(json.dumps(gt, indent=2, ensure_ascii=False), encoding="utf-8")
    return xlsx_path, gt_path


def generate_benchmark_dataset(
    n_rows: int = 1000,
    seed: int = 20261209,
    output_path: Path | None = None,
) -> Path:
    """Genera un Excel sintético variado de N filas (sets, sueltos, bilingüe, DIN/ISO/ASTM, huecos)."""
    rng = random.Random(seed)
    target = output_path or (SYNTHETIC_DIR / f"benchmark_{n_rows}.xlsx")
    target.parent.mkdir(parents=True, exist_ok=True)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "MTO"
    ws.append([f"MTO SINTETICO BENCHMARK ({n_rows} FILAS, SEED={seed})"])
    ws.append([None] * 6)
    ws.append(["ITEM", "DESCRIPCION", "MATERIAL", "MEDIDA", "CANT.", "UD"])

    metric_diams = ["M8", "M10", "M12", "M16", "M20", "M24", "M27", "M30"]
    metric_lens = [25, 30, 40, 50, 60, 70, 80, 90, 100, 120, 150, 200]
    inch_diams = ['1/2"', '5/8"', '3/4"', '7/8"', '1"', '1-1/8"', '1-1/4"']
    inch_lens_mm = [90, 110, 130, 150, 180]
    inch_lens_in = ['3"', '4"', '5"', '6"']

    bolt_din = ["DIN 931", "DIN 933", "DIN 912", "DIN 603", "DIN 7991", "DIN 960", "DIN 961", "ISO 4014", "ISO 4017"]
    nut_din = ["DIN 934", "DIN 985", "DIN 982", "DIN 6923", "ISO 4032"]
    washer_din = ["DIN 125", "DIN 125 A", "DIN 9021", "DIN 440", "ISO 7089"]
    bolt_grades = ["8.8", "10.9", "12.9", "A2-70", "A4-70", "A4-80", "GRADE 5", "GRADE 8", "316", "304"]
    nut_grades = ["8", "10", "A2-70", "A4-70", "A4-80", "8.8"]
    washer_grades = ["100HV", "140HV", "200HV", "300HV", "A4-70", None]
    finishes_es = ["", "cincado", "zincado", "galvanizado en caliente", "HDG", "geomet", "dacromet", "pavonado", "fosfatado", "bicromatado"]
    finishes_en = ["", "zinc plated", "ZN", "ZP", "HDG", "hot dip galvanized", "geomet", "phosphated", "YZP", "BL"]
    materials_es = ["acero", "acero inoxidable", "inox", ""]
    materials_en = ["steel", "stainless steel", ""]

    for i in range(1, n_rows + 1):
        kind = rng.choices(
            ["single_bolt", "single_nut", "single_washer", "single_rod", "set_metric", "set_astm"],
            weights=[26, 14, 12, 8, 25, 15],
        )[0]
        qty = rng.choice([10, 20, 24, 30, 40, 50, 60, 75, 80, 100, 120, 160, 200, 250, 300, 500])
        lang = rng.choice(["es", "en"])

        if kind == "single_bolt":
            d = rng.choice(metric_diams)
            l = rng.choice(metric_lens)
            norm = rng.choice(bolt_din)
            grade = rng.choice(bolt_grades)
            mat = rng.choice(materials_es if lang == "es" else materials_en)
            fin = rng.choice(finishes_es if lang == "es" else finishes_en)
            unit_l = rng.choice([" mm", ""])
            head = rng.choice(["Tornillo hexagonal", "Tornillo Allen", "Tornillo"]) if lang == "es" else rng.choice(["HEX BOLT", "SOCKET SCREW", "BOLT"])
            parts = [head, mat, norm, f"{d}x{l}{unit_l}", grade, fin]
            desc = ", ".join(p for p in parts if p)
            mat_col = mat if mat and rng.random() < 0.5 else grade
            med_col = f"{d}x{l}"
        elif kind == "single_nut":
            d = rng.choice(metric_diams)
            norm = rng.choice(nut_din)
            grade = rng.choice(nut_grades)
            mat = rng.choice(materials_es if lang == "es" else materials_en)
            fin = rng.choice(finishes_es if lang == "es" else finishes_en)
            head = rng.choice(["Tuerca hexagonal", "Tuerca autoblocante", "Tuerca"]) if lang == "es" else rng.choice(["HEX NUT", "LOCK NUT", "NUT"])
            parts = [head, mat, norm, d, grade, fin]
            desc = ", ".join(p for p in parts if p)
            mat_col = mat if mat and rng.random() < 0.5 else grade
            med_col = d
        elif kind == "single_washer":
            d = rng.choice(metric_diams)
            norm = rng.choice(washer_din)
            grade = rng.choice(washer_grades)
            mat = rng.choice(materials_es if lang == "es" else materials_en)
            fin = rng.choice(finishes_es if lang == "es" else finishes_en)
            head = "Arandela plana" if lang == "es" else "FLAT WASHER"
            parts = [head, mat, norm, d, grade or "", fin]
            desc = ", ".join(p for p in parts if p)
            mat_col = mat or (grade or "")
            med_col = d
        elif kind == "single_rod":
            d = rng.choice(metric_diams)
            l = rng.choice([500, 1000, 2000])
            grade = rng.choice(["8.8", "A4-70", "A2-70"])
            mat = rng.choice(materials_es if lang == "es" else materials_en)
            head = "Varilla roscada" if lang == "es" else "THREADED ROD"
            parts = [head, mat, "DIN 975", f"{d} x {l} mm", grade]
            desc = ", ".join(p for p in parts if p)
            mat_col = mat or grade
            med_col = f"{d}x{l}"
        elif kind == "set_metric":
            d = rng.choice(metric_diams)
            l = rng.choice(metric_lens)
            b_norm = rng.choice(["DIN 931", "DIN 933", "DIN931", "DIN933"])
            n_norm = rng.choice(["DIN 934", "DIN934", ""])
            w_norm = rng.choice(["DIN 125", "DIN125", ""])
            grade = rng.choice(["8.8", "10.9", "A4-70", "A2"])
            fin = rng.choice(finishes_es if lang == "es" else finishes_en)
            include_washer = rng.random() < 0.65
            explicit_mult = rng.random() < 0.5
            mult_n = rng.choice(["1 ", "2 "]) if explicit_mult else ""
            mult_w = rng.choice(["1 ", "2 "]) if explicit_mult else ""
            if lang == "es":
                sec = f"con {mult_n}tuerca{'s' if mult_n.startswith('2') else ''} {n_norm}".strip()
                if include_washer:
                    sec += f" y {mult_w}arandela{'s' if mult_w.startswith('2') else ''} {w_norm}".strip()
                tail = ", ".join(p for p in [grade, fin] if p)
                desc = f"Tornillo {b_norm} {d} x {l} {sec}" + (f", {tail}" if tail else "")
            else:
                sec = f"with {mult_n}NUT {n_norm}".strip()
                if include_washer:
                    sec += f" and {mult_w}WASHER {w_norm}".strip()
                tail = ", ".join(p for p in [grade, fin] if p)
                desc = f"BOLT {b_norm} {d}x{l} {sec}" + (f", {tail}" if tail else "")
            mat_col = grade
            med_col = f"{d}x{l}"
        else:  # set_astm
            d = rng.choice(inch_diams)
            use_in_len = rng.random() < 0.35
            l_str = rng.choice(inch_lens_in) if use_in_len else f"{rng.choice(inch_lens_mm)} LG"
            n_mult = rng.choice(["2", "1"])
            w_part = rng.choice([f", 2 WASHER {d}, ASTM F436", ", 1 WASHER ASTM F436", ""])
            mat = rng.choice(["steel ", ""])
            desc = f"STUD BOLT {mat}{d} X {l_str}, ASTM A193, GR B7, W/{n_mult} HEX. NUT {d}, ASTM A194, GR 2H{w_part}"
            mat_col = "ASTM A193 GR B7/A194 GR 2H"
            med_col = f"{d} X {l_str.replace(' LG', '')}"

        ws.append([f"SYN-{i:04d}", desc, mat_col, med_col, qty, "uds"])

    wb.save(target)
    wb.close()
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description="Genera datasets sintéticos reproducibles.")
    parser.add_argument("--functional", action="store_true", help="Genera functional_rows.xlsx + GT.")
    parser.add_argument("--benchmark-rows", type=int, default=0, help="Genera benchmark de N filas.")
    parser.add_argument("--seed", type=int, default=20261209)
    args = parser.parse_args()

    if args.functional or args.benchmark_rows == 0:
        x_path, g_path = generate_functional_fixtures()
        print(f"Fixtures funcionales generados: {x_path} y {g_path}")
    if args.benchmark_rows > 0:
        b_path = generate_benchmark_dataset(args.benchmark_rows, seed=args.seed)
        print(f"Dataset benchmark generado: {b_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
