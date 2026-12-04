"""CDM (Conjunction Data Message) generation and PDF rendering.

The JSON form follows the spirit of CCSDS ODM 508.0 (CDM) with a small number
of SDA-specific extensions.  The PDF is a self-contained operator report; it
uses only local fonts and therefore works in an air-gapped environment.
"""
from __future__ import annotations

import io
import json
from datetime import datetime, timezone
from typing import Any

from reportlab.graphics.shapes import Circle, Drawing, Line, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    HRFlowable,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from app.models.schemas import Conjunction

RISK_COLORS = {
    "green": colors.HexColor("#22c55e"),
    "amber": colors.HexColor("#f59e0b"),
    "red": colors.HexColor("#ef4444"),
}


def build_cdm(conjunction: Conjunction, generated_at: datetime | None = None) -> dict[str, Any]:
    generated_at = generated_at or datetime.now(timezone.utc)
    return {
        "ccsds_cdm_version": "1.0",
        "message_id": conjunction.conjunction_id,
        "message_type": "CDM",
        "message_created": generated_at.isoformat(),
        "tca": conjunction.tca.isoformat(),
        "time_uncertainty_seconds": 1.0,
        "miss_distance": {
            "value": conjunction.miss_distance_km,
            "units": "km",
            "method": "SGP4 fine-grained propagation",
        },
        "relative_velocity": {
            "value": conjunction.relative_velocity_km_s,
            "units": "km/s",
        },
        "collision_probability": {
            "value": conjunction.probability_of_collision,
            "method": "simplified 2-D Gaussian hard-body approximation",
            "sigma_km": conjunction.covariance_sigma_km,
            "hard_body_radius_km": conjunction.hard_body_radius_km,
        },
        "relative_position_ecef_km": {
            "value": conjunction.relative_position_ecef_km,
            "units": "km",
        },
        "relative_velocity_ecef_km_s": {
            "value": conjunction.relative_velocity_ecef_km_s,
            "units": "km/s",
        },
        "b_plane": {
            "components_km": conjunction.b_plane_components_km,
            "description": "Miss vector projected normal to the relative velocity",
        },
        "risk": {
            "level": conjunction.risk_level,
            "score": conjunction.risk_score,
        },
        "screening": {
            "window_hours": conjunction.screening_window_hours,
            "frame": "ECEF",
            "propagator": "SGP4",
        },
        "objects": [
            {
                "object_type": "PRIMARY",
                "norad_id": conjunction.primary_norad_id,
                "name": conjunction.primary_name,
                "position_ecef_km": conjunction.primary_position_ecef_km,
            },
            {
                "object_type": "SECONDARY",
                "norad_id": conjunction.secondary_norad_id,
                "name": conjunction.secondary_name,
                "position_ecef_km": conjunction.secondary_position_ecef_km,
            },
        ],
        "extensions": {
            "producer": "SDA Orbital Conjunction Analyzer",
            "air_gapped": True,
        },
    }


def cdm_json(conjunction: Conjunction) -> bytes:
    return json.dumps(build_cdm(conjunction), indent=2).encode("utf-8")


def _style_sheet() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    return {
        "title": ParagraphStyle(
            "SdaTitle",
            parent=base["Title"],
            fontSize=20,
            textColor=colors.HexColor("#e2e8f0"),
            alignment=TA_CENTER,
            spaceAfter=2,
        ),
        "subtitle": ParagraphStyle(
            "SdaSubtitle",
            parent=base["Normal"],
            fontSize=9,
            textColor=colors.HexColor("#94a3b8"),
            alignment=TA_CENTER,
            spaceAfter=10,
        ),
        "h2": ParagraphStyle(
            "SdaH2",
            parent=base["Heading2"],
            fontSize=12,
            textColor=colors.HexColor("#38bdf8"),
            spaceBefore=10,
            spaceAfter=4,
        ),
        "body": ParagraphStyle(
            "SdaBody",
            parent=base["Normal"],
            fontSize=8.5,
            leading=11,
        ),
    }


def _b_plane_drawing(conjunction: Conjunction) -> Drawing:
    """Small B-plane sketch: hard body at the origin, miss vector as a point."""
    width, height = 150 * mm, 55 * mm
    drawing = Drawing(width, height)
    drawing.add(
        String(width / 2.0, height - 10, "B-plane encounter geometry (km)",
               fontName="Helvetica-Bold", fontSize=8, fillColor=RISK_COLORS.get(conjunction.risk_level, colors.grey))
    )
    cx, cy = width / 2.0, height / 2.0 - 4
    components = conjunction.b_plane_components_km or {}
    e1 = float(components.get("e1_km", conjunction.miss_distance_km))
    e2 = float(components.get("e2_km", 0.0))
    span = max(abs(e1), abs(e2), conjunction.hard_body_radius_km * 1000.0, 1.0)
    scale = (min(width, height) * 0.35) / span
    # Hard-body circle (radius exaggerated to remain visible).
    body_r = max(2.0, conjunction.hard_body_radius_km * 1000.0 * scale)
    drawing.add(Circle(cx, cy, body_r, fillColor=colors.HexColor("#ef4444"), strokeColor=None))
    drawing.add(Line(cx - 6, cy, cx + 6, cy, strokeColor=colors.HexColor("#64748b"), strokeWidth=0.5))
    drawing.add(Line(cx, cy - 6, cx, cy + 6, strokeColor=colors.HexColor("#64748b"), strokeWidth=0.5))
    px, py = cx + e1 * scale, cy + e2 * scale
    drawing.add(Line(cx, cy, px, py, strokeColor=colors.HexColor("#38bdf8"), strokeWidth=1.0))
    drawing.add(Circle(px, py, 2.5, fillColor=colors.HexColor("#38bdf8"), strokeColor=None))
    drawing.add(
        String(px + 4, py + 3, f"miss {conjunction.miss_distance_km:.3f} km",
               fontName="Helvetica", fontSize=6.5, fillColor=colors.HexColor("#e2e8f0"))
    )
    return drawing


def render_pdf(conjunction: Conjunction) -> bytes:
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=f"CDM {conjunction.conjunction_id}",
        author="SDA Orbital Conjunction Analyzer",
    )
    styles = _style_sheet()
    accent = RISK_COLORS.get(conjunction.risk_level, colors.grey)
    story: list[Any] = [
        Paragraph("SPACE DOMAIN AWARENESS", styles["title"]),
        Paragraph("Conjunction Data Message (CDM) — Operator Report", styles["subtitle"]),
        HRFlowable(width="100%", thickness=1.2, color=accent, spaceAfter=8),
    ]

    summary = [
        ["Message ID", conjunction.conjunction_id],
        ["Time of Closest Approach (UTC)", conjunction.tca.strftime("%Y-%m-%d %H:%M:%S")],
        ["Miss distance", f"{conjunction.miss_distance_km:.6f} km"],
        ["Relative velocity", f"{conjunction.relative_velocity_km_s:.6f} km/s"],
        ["Probability of collision", f"{conjunction.probability_of_collision:.3e}"],
        ["Risk level", conjunction.risk_level.upper()],
        ["Risk score", f"{conjunction.risk_score:.1f} / 100"],
        ["Screening window", f"{conjunction.screening_window_hours:.1f} hours"],
    ]
    summary_table = Table(summary, colWidths=[62 * mm, 110 * mm])
    summary_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#1e293b")),
                ("TEXTCOLOR", (0, 0), (0, -1), colors.HexColor("#cbd5e1")),
                ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                ("FONTNAME", (1, 0), (1, -1), "Helvetica"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#334155")),
                ("BACKGROUND", (1, 1), (1, -1), colors.HexColor("#0f172a")),
                ("TEXTCOLOR", (1, 1), (1, -1), colors.HexColor("#e2e8f0")),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.extend([summary_table, Spacer(1, 6)])

    story.append(Paragraph("Objects", styles["h2"]))
    objects = [
        ["Role", "NORAD ID", "Name", "ECEF position (km)"],
        [
            "PRIMARY",
            str(conjunction.primary_norad_id),
            conjunction.primary_name,
            " / ".join(f"{v:.2f}" for v in conjunction.primary_position_ecef_km),
        ],
        [
            "SECONDARY",
            str(conjunction.secondary_norad_id),
            conjunction.secondary_name,
            " / ".join(f"{v:.2f}" for v in conjunction.secondary_position_ecef_km),
        ],
    ]
    obj_table = Table(objects, colWidths=[22 * mm, 20 * mm, 50 * mm, 80 * mm])
    obj_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#e2e8f0")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#334155")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    story.extend([obj_table, Spacer(1, 8)])

    story.append(Paragraph("Encounter geometry", styles["h2"]))
    geometry = [
        ["Relative position (km)", " / ".join(f"{v:.3f}" for v in conjunction.relative_position_ecef_km) or "n/a"],
        ["Relative velocity (km/s)", " / ".join(f"{v:.3f}" for v in conjunction.relative_velocity_ecef_km_s) or "n/a"],
        ["B-plane e1 / e2 (km)",
         f"{conjunction.b_plane_components_km.get('e1_km', float('nan')):.3f} / "
         f"{conjunction.b_plane_components_km.get('e2_km', float('nan')):.3f}"],
    ]
    geometry_table = Table(geometry, colWidths=[62 * mm, 110 * mm])
    geometry_table.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                ("FONTNAME", (1, 0), (1, -1), "Helvetica"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#334155")),
                ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#1e293b")),
                ("TEXTCOLOR", (0, 0), (0, -1), colors.HexColor("#cbd5e1")),
                ("BACKGROUND", (1, 0), (1, -1), colors.HexColor("#0f172a")),
                ("TEXTCOLOR", (1, 0), (1, -1), colors.HexColor("#e2e8f0")),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    story.extend([geometry_table, Spacer(1, 6), _b_plane_drawing(conjunction), Spacer(1, 8)])

    story.append(Paragraph("Method & caveats", styles["h2"]))
    story.append(
        Paragraph(
            "Positions are propagated with SGP4 from the cached CelesTrak TLE catalogue. "
            "The probability of collision is a simplified 2-D Gaussian hard-body "
            "approximation intended for screening and prioritisation, not for "
            "operational conjunction assessment. Covariance is assumed isotropic "
            f"with sigma = {conjunction.covariance_sigma_km:.2f} km and a combined "
            f"hard-body radius of {conjunction.hard_body_radius_km * 1000:.0f} m.",
            styles["body"],
        )
    )
    story.append(Spacer(1, 10))
    story.append(
        HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#334155"))
    )
    story.append(
        Paragraph(
            "Generated by SDA Orbital Conjunction Analyzer · Air-gapped · "
            f"{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC",
            styles["subtitle"],
        )
    )
    doc.build(story)
    return buffer.getvalue()