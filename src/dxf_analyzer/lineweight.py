"""Rozpoznanie konturu po grubości linii (DXF z grubościami, PDF wektorowy).

Na rysunkach technicznych krawędzie widoczne rysuje się linią grubą (0,35–0,7 mm), a wymiary, osie,
kreskowanie, ramki widoków i napisy – cienką. Gdy rysunek ma wyraźnie dwie klasy grubości, zostawiamy
tylko grube linie: wymiary stykające się z konturem i ramki wokół rzutów przestają go powiększać.
"""

from __future__ import annotations

import numpy as np

from .models import Segment

MIN_CLASS_SHARE = 0.05  # klasa grubości liczy się od 5% długości linii
MAX_THICK_SHARE = 0.7
MIN_RATIO = 1.5  # gruba co najmniej 1,5× grubsza od cienkiej
MAX_UNKNOWN_SHARE = 0.2


def keep_thick_lines(segments: list[Segment]) -> tuple[list[Segment], bool]:
    """Zwraca (segmenty grube, czy filtr zadziałał). Bez wyraźnych klas grubości – bez zmian."""
    lengths: dict[float | None, float] = {}
    for s in segments:
        p = np.asarray(s.points, dtype=float)
        key = None if s.lineweight is None else round(s.lineweight, 2)
        lengths[key] = lengths.get(key, 0.0) + float(np.hypot(*np.diff(p, axis=0).T).sum())
    total = sum(lengths.values()) or 1.0
    if lengths.get(None, 0.0) / total > MAX_UNKNOWN_SHARE:
        return segments, False
    major = [w for w, length in lengths.items() if w and length / total >= MIN_CLASS_SHARE]
    if len(major) < 2:
        return segments, False
    thick, thin = max(major), min(major)
    threshold = thick * 0.75
    share = sum(length for w, length in lengths.items() if w and w >= threshold) / total
    if thick < thin * MIN_RATIO or not MIN_CLASS_SHARE <= share <= MAX_THICK_SHARE:
        return segments, False
    return [s for s in segments if s.lineweight is not None and s.lineweight >= threshold], True
